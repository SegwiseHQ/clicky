"""Query interface component for ClickHouse Client."""

import datetime
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

import sqlparse
from dearpygui.dearpygui import *

from config import (
    DEFAULT_TAB_LABEL,
    MAX_CELL_LENGTH,
    MAX_QUERY_TABS,
    QUERY_INPUT_HEIGHT,
    RESULT_PAGE_SIZE,
    RESULT_ROWS_PER_FRAME,
)
from database import ConnectionPool, DatabaseManager
from icon_manager import icon_manager
from query_results import QueryPreview, StoredQueryResult, collect_query_result

logger = logging.getLogger(__name__)

MIN_QUERY_INPUT_HEIGHT = 80
MAX_QUERY_INPUT_HEIGHT = 600
RESIZER_HEIGHT = 6

# ---------------------------------------------------------------------------
# Per-tab state
# ---------------------------------------------------------------------------


@dataclass
class QueryTabState:
    """All mutable state for a single query tab."""

    tab_id: int
    label: str
    tab_tag: str
    input_tag: str
    run_btn_tag: str
    save_btn_tag: str
    resizer_tag: str
    results_window_tag: str

    query_running: bool = False
    input_height: int = QUERY_INPUT_HEIGHT
    current_result_group_tag: str | None = None
    current_table_tag: str | None = None
    table_counter: int = 0
    preview: QueryPreview | None = None
    query_result: StoredQueryResult | None = None
    result_page_index: int = 0
    render_generation: int = 0
    loading_indicator: str | None = None
    loading_animation_running: bool = False


# ---------------------------------------------------------------------------
# Tabbed query interface
# ---------------------------------------------------------------------------


class TabbedQueryInterface:
    """Manages multiple independent query tabs, each with its own DB connection."""

    def __init__(
        self,
        connection_pool: ConnectionPool,
        db_manager: DatabaseManager,
        theme_manager=None,
        async_worker=None,
    ):
        self.connection_pool = connection_pool
        self.db_manager = db_manager
        self.theme_manager = theme_manager
        self.async_worker = async_worker
        self.status_callback: Callable[[str, bool], None] | None = None

        self._tabs: dict[int, QueryTabState] = {}
        self._tab_counter = 0
        self._resizing_tab_id: int | None = None
        self._resize_start_y: float = 0
        self._resize_start_height: int = 0
        self._resize_handlers_ready = False
        self._themed_resizer_tab_id: int | None = None
        self.table_theme = None
        self._setup_table_theme()

    def _setup_table_theme(self):
        if self.theme_manager:
            self.table_theme = self.theme_manager.get_theme("table_enhanced")
        else:
            with theme() as self.table_theme, theme_component(mvTable):
                add_theme_style(mvStyleVar_CellPadding, 8, 8)
                add_theme_style(mvStyleVar_ItemSpacing, 0, 4)

    def _setup_resize_handlers(self):
        import dearpygui.dearpygui as dpg

        with dpg.handler_registry(tag="query_resize_handler_registry"):
            dpg.add_mouse_click_handler(callback=self._on_resize_mouse_down)
            dpg.add_mouse_release_handler(callback=self._on_resize_mouse_up)
        self._resize_handlers_ready = True

    def _is_mouse_over_resizer(self, state):
        """Check if mouse is over a resizer button."""
        try:
            return is_item_hovered(state.resizer_tag)
        except Exception:
            return False

    def _on_resize_mouse_down(self, sender, app_data):
        for tab_id, state in self._tabs.items():
            if not does_item_exist(state.resizer_tag):
                continue
            if self._is_mouse_over_resizer(state):
                _, my = get_mouse_pos(local=False)
                self._resizing_tab_id = tab_id
                self._resize_start_y = my
                self._resize_start_height = state.input_height
                break

    def _on_resize_mouse_up(self, sender, app_data):
        self._resizing_tab_id = None

    def update_resize(self):
        """Call each frame to handle query input resizing."""
        if not self._resize_handlers_ready:
            self._setup_resize_handlers()

        if (
            self._resizing_tab_id is not None
            and self._resizing_tab_id not in self._tabs
        ):
            self._resizing_tab_id = None

        # Theme bindings are DearPyGUI commands. Only send them when drag state
        # changes instead of rebinding every tab on every rendered frame.
        if self.theme_manager and self._themed_resizer_tab_id != self._resizing_tab_id:
            for tab_id in {
                self._themed_resizer_tab_id,
                self._resizing_tab_id,
            } - {None}:
                state = self._tabs.get(tab_id)
                if state and does_item_exist(state.resizer_tag):
                    bind_item_theme(
                        state.resizer_tag,
                        self.theme_manager.get_theme(
                            "resizer_active"
                            if tab_id == self._resizing_tab_id
                            else "resizer"
                        ),
                    )
            self._themed_resizer_tab_id = self._resizing_tab_id

        if self._resizing_tab_id is None:
            return
        state = self._tabs.get(self._resizing_tab_id)
        _, my = get_mouse_pos(local=False)
        delta = my - self._resize_start_y
        new_height = int(self._resize_start_height + delta)
        new_height = max(
            MIN_QUERY_INPUT_HEIGHT, min(MAX_QUERY_INPUT_HEIGHT, new_height)
        )
        if new_height != state.input_height:
            state.input_height = new_height
            configure_item(state.input_tag, height=new_height)

    def set_status_callback(self, callback: Callable[[str, bool], None]):
        self.status_callback = callback

    # ------------------------------------------------------------------
    # Tab lifecycle
    # ------------------------------------------------------------------

    def create_tab(self) -> int:
        """Create a new query tab. Returns tab_id, or -1 if at limit."""
        if len(self._tabs) >= MAX_QUERY_TABS:
            if self.status_callback:
                self.status_callback(f"Maximum of {MAX_QUERY_TABS} tabs allowed", True)
            return -1

        tab_id = self._tab_counter
        self._tab_counter += 1

        label = f"{DEFAULT_TAB_LABEL} {tab_id + 1}"
        state = QueryTabState(
            tab_id=tab_id,
            label=label,
            tab_tag=f"query_tab_{tab_id}",
            input_tag=f"query_input_{tab_id}",
            run_btn_tag=f"run_query_btn_{tab_id}",
            save_btn_tag=f"save_json_btn_{tab_id}",
            resizer_tag=f"query_resizer_{tab_id}",
            results_window_tag=f"results_window_{tab_id}",
        )
        self._tabs[tab_id] = state
        self._build_tab_ui(state)
        set_value("query_tab_bar", state.tab_tag)
        return tab_id

    def _build_tab_ui(self, state: QueryTabState):
        """Build the DPG UI for a single tab (must be called on main thread)."""
        with tab(
            tag=state.tab_tag,
            parent="query_tab_bar",
            closable=True,
            label=state.label,
        ):
            add_input_text(
                tag=state.input_tag,
                multiline=True,
                width=-1,
                height=QUERY_INPUT_HEIGHT,
            )
            if self.theme_manager:
                bind_item_theme(
                    state.input_tag,
                    self.theme_manager.get_theme("input_enhanced"),
                )

            # Drag handle to resize query input vertically
            add_button(
                tag=state.resizer_tag,
                label="━━━",
                width=-1,
                height=RESIZER_HEIGHT,
            )
            if self.theme_manager:
                bind_item_theme(
                    state.resizer_tag,
                    self.theme_manager.get_theme("resizer"),
                )

            with group(horizontal=True):
                add_button(
                    label=f"{icon_manager.get('query')} Run Query",
                    tag=state.run_btn_tag,
                    callback=self._make_run_callback(state.tab_id),
                )
                if self.theme_manager:
                    bind_item_theme(
                        state.run_btn_tag,
                        self.theme_manager.get_theme("button_primary"),
                    )

                add_button(
                    label=f"{icon_manager.get('export')} Save as JSON",
                    tag=state.save_btn_tag,
                    show=False,
                    callback=self._make_save_callback(state.tab_id),
                )
                if self.theme_manager:
                    bind_item_theme(
                        state.save_btn_tag,
                        self.theme_manager.get_theme("button_primary"),
                    )

            add_separator()

            with child_window(
                label=f"{icon_manager.get('table')} Results",
                tag=state.results_window_tag,
                border=True,
                height=-1,
            ):
                pass

        with popup(
            parent=state.tab_tag,
            mousebutton=1,
            tag=f"tab_ctx_{state.tab_id}",
        ):
            add_menu_item(
                label="Rename",
                callback=self._make_rename_callback(state.tab_id),
            )

    def _make_rename_callback(self, tab_id: int):
        def callback(sender, data):
            self._show_rename_modal(tab_id)

        return callback

    def _show_rename_modal(self, tab_id: int):
        state = self._tabs.get(tab_id)
        if state is None:
            return

        modal_tag = f"rename_modal_{tab_id}"
        input_tag = f"rename_input_{tab_id}"

        if does_item_exist(modal_tag):
            delete_item(modal_tag)

        ok_btn_tag = f"rename_ok_{tab_id}"
        cancel_btn_tag = f"rename_cancel_{tab_id}"

        with window(
            tag=modal_tag,
            label="Rename Tab",
            modal=True,
            no_resize=True,
            no_move=False,
            width=300,
            height=100,
            pos=[
                get_viewport_width() // 2 - 150,
                get_viewport_height() // 2 - 50,
            ],
        ):
            add_input_text(
                tag=input_tag,
                default_value=state.label,
                width=-1,
                on_enter=True,
                callback=self._make_apply_rename(tab_id),
            )
            if self.theme_manager:
                bind_item_theme(
                    input_tag,
                    self.theme_manager.get_theme("connection_input"),
                )
            with group(horizontal=True):
                add_button(
                    label="OK",
                    tag=ok_btn_tag,
                    callback=self._make_apply_rename(tab_id),
                    width=80,
                )
                if self.theme_manager:
                    bind_item_theme(
                        ok_btn_tag,
                        self.theme_manager.get_theme("button_primary"),
                    )
                add_button(
                    label="Cancel",
                    tag=cancel_btn_tag,
                    callback=self._make_cancel_rename(tab_id),
                    width=80,
                )
                if self.theme_manager:
                    bind_item_theme(
                        cancel_btn_tag,
                        self.theme_manager.get_theme("button_secondary"),
                    )

        focus_item(input_tag)

    def _make_apply_rename(self, tab_id: int):
        def callback(sender, data):
            self._apply_rename(tab_id)

        return callback

    def _make_cancel_rename(self, tab_id: int):
        def callback(sender, data):
            self._cancel_rename(tab_id)

        return callback

    def _apply_rename(self, tab_id: int):
        state = self._tabs.get(tab_id)
        if state is None:
            return

        input_tag = f"rename_input_{tab_id}"
        modal_tag = f"rename_modal_{tab_id}"

        new_label = get_value(input_tag).strip()
        if new_label:
            state.label = new_label
            configure_item(state.tab_tag, label=new_label)

        if does_item_exist(modal_tag):
            delete_item(modal_tag)

    def _cancel_rename(self, tab_id: int):
        modal_tag = f"rename_modal_{tab_id}"
        if does_item_exist(modal_tag):
            delete_item(modal_tag)

    def _make_run_callback(self, tab_id: int):
        def callback(sender, data):
            self._run_query_for_tab(tab_id)

        return callback

    def _make_save_callback(self, tab_id: int):
        def callback(sender, data):
            self._save_as_json_for_tab(tab_id)

        return callback

    def poll_closed_tabs(self):
        """Called each frame to detect tabs closed via the DPG X button."""
        closed_ids = [
            tab_id
            for tab_id, state in list(self._tabs.items())
            if not does_item_exist(state.tab_tag) or not is_item_shown(state.tab_tag)
        ]
        for tab_id in closed_ids:
            self._close_tab_state(tab_id)

        # Enforce minimum 1 tab
        if len(self._tabs) == 0:
            self.create_tab()

    def _close_tab_state(self, tab_id: int):
        """Clean up state for a tab that has been closed."""
        state = self._tabs.pop(tab_id, None)
        if state is None:
            return
        if self.async_worker:
            self.async_worker.cancel_pending(("query", tab_id))
        for tag in (
            f"tab_ctx_{tab_id}",
            f"rename_modal_{tab_id}",
            f"json_save_file_dialog_{tab_id}",
        ):
            if does_item_exist(tag):
                delete_item(tag)
        if does_item_exist(state.tab_tag):
            delete_item(state.tab_tag)
        self.connection_pool.release(tab_id)

    # ------------------------------------------------------------------
    # Query execution
    # ------------------------------------------------------------------

    def _run_query_for_tab(self, tab_id: int):
        state = self._tabs.get(tab_id)
        if state is None:
            return

        if state.query_running:
            if self.status_callback:
                self.status_callback(
                    "A query is already running in this tab, please wait...", True
                )
            return

        if not self.connection_pool.is_configured:
            if self.status_callback:
                self.status_callback("Not connected to database", True)
            return

        query = get_value(state.input_tag).strip()
        if not query:
            if self.status_callback:
                self.status_callback("Query is empty", True)
            return

        try:
            token = self.connection_pool.prepare_query(tab_id)
        except RuntimeError:
            if self.status_callback:
                self.status_callback("Not connected to database", True)
            return

        original_query = query
        query = self._add_default_limit(query)
        if query != original_query and self.status_callback:
            self.status_callback("Added default LIMIT 100 to query", False)

        state.preview = None
        state.query_result = None
        state.result_page_index = 0
        state.query_running = True
        if does_item_exist(state.save_btn_tag):
            configure_item(state.save_btn_tag, show=False)
        self._show_loading(state)

        if self.async_worker:
            self.async_worker.run_async(
                task=lambda: self._execute_query_task(tab_id, query, token),
                on_done=lambda payload: self._on_query_done(tab_id, payload, token),
                on_error=lambda e: self._on_query_error(tab_id, e),
                key=("query", tab_id),
            )
        else:
            try:
                result = self._execute_query_task(tab_id, query, token)
                self._on_query_done(tab_id, result, token)
            except Exception as e:
                self._on_query_error(tab_id, e)

    def _execute_query_task(self, tab_id: int, query: str, token: object):
        """Read result blocks in the worker and deliver the first page separately."""

        def publish(preview):
            if self.async_worker:
                self.async_worker.post_ui(
                    lambda: self._on_query_preview(tab_id, preview, token)
                )
            else:
                self._on_query_preview(tab_id, preview, token)

        def check_current():
            if not self.connection_pool.is_current(tab_id, token):
                raise RuntimeError("The connection changed. Run the query again.")

        result = self.connection_pool.execute_query(
            tab_id, query, token=token, streaming=True
        )
        return collect_query_result(result, publish, check_current)

    def _on_query_preview(self, tab_id: int, preview: QueryPreview, token: object):
        state = self._tabs.get(tab_id)
        if state is None or not self.connection_pool.is_current(tab_id, token):
            return
        state.preview = preview
        self._render_result_page(tab_id)

    def _on_query_done(self, tab_id: int, result: StoredQueryResult, token: object):
        """Main-thread callback when query completes successfully."""
        state = self._tabs.get(tab_id)
        if state is None:
            return
        if not self.connection_pool.is_current(tab_id, token):
            self._on_query_error(
                tab_id, RuntimeError("The connection changed. Run the query again.")
            )
            return

        if not result.row_count:
            self._hide_loading(state)
            if self.status_callback:
                self.status_callback("Query executed successfully (no results)", False)
            state.query_running = False
            return

        preview_visible = state.preview is not None
        state.preview = result.preview
        state.query_result = result
        if does_item_exist(state.save_btn_tag):
            configure_item(state.save_btn_tag, show=True)

        if preview_visible:
            self._update_result_pager(state)
        else:
            self._render_result_page(tab_id)
        if self.status_callback:
            self.status_callback(
                f"Query complete. Received {result.row_count:,} rows.", False
            )
        state.query_running = False

    def _on_query_error(self, tab_id: int, e: Exception):
        """Main-thread callback when query raises an exception."""
        state = self._tabs.get(tab_id)
        if state is None:
            return
        self._hide_loading(state)
        self._clear_current_results(state)
        state.preview = None
        state.query_result = None
        state.result_page_index = 0
        if does_item_exist(state.save_btn_tag):
            configure_item(state.save_btn_tag, show=False)
        if self.status_callback:
            self.status_callback(f"Query failed: {str(e)}", True)
        state.query_running = False

    # ------------------------------------------------------------------
    # Table setup
    # ------------------------------------------------------------------

    def _setup_results_table(
        self,
        state: QueryTabState,
        columns,
        column_types=None,
        parent: str | None = None,
    ):
        if column_types is None:
            column_types = {}

        if state.loading_indicator:
            self._hide_loading(state)

        state.table_counter += 1
        state.current_table_tag = f"query_result_{state.tab_id}_{state.table_counter}"

        add_table(
            tag=state.current_table_tag,
            parent=parent or state.results_window_tag,
            borders_innerH=True,
            borders_innerV=True,
            borders_outerH=True,
            borders_outerV=True,
            header_row=True,
            scrollX=True,
            scrollY=True,
            freeze_rows=1,
            clipper=True,
            height=-1,
            width=-1,
            resizable=True,
            policy=mvTable_SizingFixedFit,
        )

        if self.table_theme:
            bind_item_theme(state.current_table_tag, self.table_theme)

        for col in columns:
            col_type = column_types.get(col, "")
            header_label = f"{col_type}\n{col}" if col_type else str(col)
            column_tag = f"col_{state.current_table_tag}_{col}"
            add_table_column(
                tag=column_tag,
                label=header_label,
                parent=state.current_table_tag,
                init_width_or_weight=350,
                width_stretch=False,
                width_fixed=False,
                no_resize=False,
            )

        for col in columns:
            column_tag = f"col_{state.current_table_tag}_{col}"
            try:
                configure_item(column_tag, width=350)
            except Exception:
                try:
                    set_item_width(column_tag, 350)
                except Exception:
                    pass

    def _clear_current_results(self, state: QueryTabState) -> None:
        """Remove the current result group, including its table and pager."""
        if state.current_result_group_tag and does_item_exist(
            state.current_result_group_tag
        ):
            delete_item(state.current_result_group_tag)
        elif state.current_table_tag and does_item_exist(state.current_table_tag):
            delete_item(state.current_table_tag)
        state.current_result_group_tag = None
        state.current_table_tag = None

    def _render_result_page(self, tab_id: int) -> None:
        """Create one bounded page and enqueue its rows in small frame chunks."""
        state = self._tabs.get(tab_id)
        if state is None or state.preview is None:
            return

        preview = state.preview
        display_rows = len(preview.rows)
        page_count = max(1, (display_rows + RESULT_PAGE_SIZE - 1) // RESULT_PAGE_SIZE)
        state.result_page_index = max(0, min(state.result_page_index, page_count - 1))
        page_start = state.result_page_index * RESULT_PAGE_SIZE
        page_end = min(page_start + RESULT_PAGE_SIZE, display_rows)
        page_rows = preview.rows[page_start:page_end]

        state.render_generation += 1
        generation = state.render_generation
        self._clear_current_results(state)
        self._hide_loading(state)

        next_counter = state.table_counter + 1
        result_group_tag = f"query_result_group_{tab_id}_{next_counter}"
        pager_tag = f"query_result_pager_{tab_id}_{next_counter}"
        add_group(tag=result_group_tag, parent=state.results_window_tag)
        add_group(tag=pager_tag, parent=result_group_tag, horizontal=True)
        state.current_result_group_tag = result_group_tag

        previous_tag = f"{pager_tag}_previous"
        next_tag = f"{pager_tag}_next"
        add_button(
            label="Previous",
            tag=previous_tag,
            parent=pager_tag,
            enabled=state.result_page_index > 0,
            callback=lambda s, d: self._change_result_page(tab_id, -1),
        )
        add_text(tag=f"{pager_tag}_range", parent=pager_tag)
        add_button(
            label="Next",
            tag=next_tag,
            parent=pager_tag,
            enabled=state.result_page_index + 1 < page_count,
            callback=lambda s, d: self._change_result_page(tab_id, 1),
        )
        add_text(
            tag=f"{pager_tag}_status", parent=result_group_tag, color=(255, 193, 7)
        )

        if self.theme_manager:
            button_theme = self.theme_manager.get_theme("button_secondary")
            bind_item_theme(previous_tag, button_theme)
            bind_item_theme(next_tag, button_theme)

        self._setup_results_table(
            state,
            preview.column_names,
            preview.column_types,
            parent=result_group_tag,
        )
        self._update_result_pager(state)
        self._queue_result_rows_chunk(tab_id, generation, page_rows, page_start, 0)

    def _update_result_pager(self, state: QueryTabState) -> None:
        """Refresh counts and paging controls without replacing the first page."""
        pager_tag = f"query_result_pager_{state.tab_id}_{state.table_counter}"
        shown = len(state.preview.rows)
        page_start = state.result_page_index * RESULT_PAGE_SIZE
        page_end = min(page_start + RESULT_PAGE_SIZE, shown)
        configure_item(f"{pager_tag}_next", enabled=page_end < shown)
        set_value(
            f"{pager_tag}_range", f"Rows {page_start + 1:,}–{page_end:,} of {shown:,}"
        )
        message = "Receiving results…" if state.query_result is None else ""
        if state.query_result and state.query_result.row_count > shown:
            message = (
                f"Display capped at {shown:,} of {state.query_result.row_count:,} returned rows. "
                "Export includes all rows."
            )
        set_value(f"{pager_tag}_status", message)
        configure_item(f"{pager_tag}_status", show=bool(message))

    def _change_result_page(self, tab_id: int, delta: int) -> None:
        state = self._tabs.get(tab_id)
        if state is None:
            return
        state.result_page_index += delta
        self._render_result_page(tab_id)

    def _queue_result_rows_chunk(
        self,
        tab_id: int,
        generation: int,
        rows,
        page_start: int,
        chunk_start: int,
    ) -> None:
        def callback():
            self._render_result_rows_chunk(
                tab_id, generation, rows, page_start, chunk_start
            )

        if self.async_worker:
            self.async_worker.post_ui(callback)
        else:
            callback()

    def _render_result_rows_chunk(
        self,
        tab_id: int,
        generation: int,
        rows,
        page_start: int,
        chunk_start: int,
    ) -> None:
        """Append a small result-row chunk, then yield to a later frame."""
        state = self._tabs.get(tab_id)
        if (
            state is None
            or generation != state.render_generation
            or not state.current_table_tag
            or not does_item_exist(state.current_table_tag)
        ):
            return

        chunk_end = min(chunk_start + RESULT_ROWS_PER_FRAME, len(rows))
        for page_row_idx in range(chunk_start, chunk_end):
            row = rows[page_row_idx]
            row_idx = page_start + page_row_idx
            with table_row(parent=state.current_table_tag):
                for col_idx, cell_value in enumerate(row):
                    original_cell = self._cell_value_to_text(cell_value)
                    formatted_cell = self._truncate_cell_text(original_cell)
                    add_selectable(
                        label=formatted_cell,
                        tag=f"query_cell_{state.tab_id}_{state.table_counter}_{row_idx}_{col_idx}",
                        span_columns=False,
                        height=0,
                        callback=self._copy_query_cell,
                        user_data=original_cell,
                    )

        if chunk_end < len(rows):
            self._queue_result_rows_chunk(
                tab_id, generation, rows, page_start, chunk_end
            )

    def _copy_query_cell(self, sender, app_data, user_data) -> None:
        value = user_data if user_data is not None else ""
        set_clipboard_text(value)
        if self.status_callback:
            preview = value[:50]
            suffix = "..." if len(value) > 50 else ""
            self.status_callback(f"Copied to clipboard: {preview}{suffix}", False)

    # ------------------------------------------------------------------
    # Loading indicator (per-tab)
    # ------------------------------------------------------------------

    def _show_loading(self, state: QueryTabState):
        self._hide_loading(state)
        state.render_generation += 1
        self._clear_current_results(state)

        ts = int(time.time())
        state.loading_indicator = f"loading_{state.tab_id}_{ts}"

        try:
            with group(tag=state.loading_indicator, parent=state.results_window_tag):
                add_spacer(height=30)
                with group(horizontal=True):
                    add_spacer(width=20)
                    with group():
                        add_text(
                            "⏳ Executing query...",
                            tag=f"{state.loading_indicator}_text",
                            color=(100, 150, 255),
                        )
                        add_spacer(height=8)
                        add_progress_bar(
                            tag=f"{state.loading_indicator}_progress",
                            default_value=-1.0,
                            width=400,
                            height=18,
                            overlay="Please wait...",
                        )
                        add_spacer(height=5)
                        add_text(
                            "Processing...",
                            tag=f"{state.loading_indicator}_help",
                            color=(120, 120, 120),
                        )
            state.loading_animation_running = True
            if self.status_callback:
                self.status_callback("Executing query...", False)
        except Exception as e:
            logger.debug("Error showing loading indicator: %s", e, exc_info=True)
            state.loading_indicator = None
            state.loading_animation_running = False

    def _hide_loading(self, state: QueryTabState):
        state.loading_animation_running = False
        if state.loading_indicator:
            try:
                if does_item_exist(state.loading_indicator):
                    delete_item(state.loading_indicator)
            except Exception as e:
                logger.debug("Error hiding loading indicator: %s", e, exc_info=True)
            state.loading_indicator = None

    # ------------------------------------------------------------------
    # Save as JSON
    # ------------------------------------------------------------------

    def _save_as_json_for_tab(self, tab_id: int):
        state = self._tabs.get(tab_id)
        if state is None:
            return
        if state.query_result is None:
            if self.status_callback:
                self.status_callback("No query results to save", True)
            return
        self._show_save_file_dialog(state)

    def _show_save_file_dialog(self, state: QueryTabState):
        result = state.query_result
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_filename = f"query_results_{timestamp}.json"
        home_dir = os.path.expanduser("~")
        downloads_dir = os.path.join(home_dir, "Downloads")
        if os.path.exists(downloads_dir):
            default_path = downloads_dir
        elif os.path.exists(home_dir):
            default_path = home_dir
        else:
            default_path = os.getcwd()

        dialog_tag = f"json_save_file_dialog_{state.tab_id}"
        if does_item_exist(dialog_tag):
            delete_item(dialog_tag)

        with file_dialog(
            directory_selector=False,
            show=True,
            callback=lambda s, d: self._save_file_dialog_callback(s, d, result),
            cancel_callback=lambda s, d: self._save_file_dialog_callback(s, {}, result),
            tag=dialog_tag,
            width=700,
            height=400,
            default_path=default_path,
            default_filename=default_filename,
        ):
            add_file_extension("JSON files (*.json){.json}", color=(0, 255, 0, 255))
            add_file_extension("All files (*.*){.*}", color=(255, 255, 255, 255))

    def _save_file_dialog_callback(self, sender, app_data, result: StoredQueryResult):
        if does_item_exist(sender):
            delete_item(sender)
        file_path = app_data.get("file_path_name")
        if not file_path:
            if self.status_callback:
                self.status_callback("Save cancelled by user", False)
            return
        if not file_path.lower().endswith(".json"):
            file_path += ".json"

        def saved(_):
            if self.status_callback:
                self.status_callback(
                    f"Query results saved to {file_path} ({result.row_count:,} rows)",
                    False,
                )

        def failed(error):
            if self.status_callback:
                self.status_callback(f"Error saving JSON file: {error}", True)

        if self.async_worker:
            if self.status_callback:
                self.status_callback("Saving query results…", False)
            self.async_worker.run_async(
                task=lambda: result.export_json(file_path),
                on_done=saved,
                on_error=failed,
            )
        else:
            try:
                result.export_json(file_path)
                saved(None)
            except Exception as error:
                failed(error)

    # ------------------------------------------------------------------
    # Helpers (shared with QueryInterface logic)
    # ------------------------------------------------------------------

    @staticmethod
    def _cell_value_to_text(val) -> str:
        if val is None:
            return "NULL"
        elif isinstance(val, bytes):
            try:
                return val.decode("utf-8", errors="replace")
            except Exception:
                return str(val)
        return val if isinstance(val, str) else str(val)

    @staticmethod
    def _truncate_cell_text(value: str) -> str:
        if len(value) > MAX_CELL_LENGTH:
            return value[: MAX_CELL_LENGTH - 3] + "..."
        return value

    @classmethod
    def _format_cell_value(cls, val) -> str:
        return cls._truncate_cell_text(cls._cell_value_to_text(val))

    @staticmethod
    def _add_default_limit(query: str) -> str:
        try:
            query_clean = query.strip()
            statements = sqlparse.parse(query_clean)
            if len(statements) != 1 or statements[0].get_type() != "SELECT":
                return query
            query_lower = query_clean.lower()
            limit_patterns = [
                r"\blimit\s+\d+\b",
                r"\blimit\s+\d+\s+offset\s+\d+\b",
                r"\boffset\s+\d+\s+limit\s+\d+\b",
            ]
            for pattern in limit_patterns:
                if re.search(pattern, query_lower):
                    return query
            if query_clean.endswith(";"):
                return query_clean[:-1] + " LIMIT 100;"
            return query_clean + " LIMIT 100"
        except Exception:
            return query
