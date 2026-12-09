"""
Unit tests for components/query_interface.py module.

Tests the TabbedQueryInterface class, focusing on tab rename
functionality and tab lifecycle management.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

# Add parent directory so we can import project modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Mock dearpygui before importing query_interface
dpg_mock = MagicMock()
sys.modules["dearpygui"] = dpg_mock
sys.modules["dearpygui.dearpygui"] = dpg_mock

# Mock config with real values
config_mock = MagicMock()
config_mock.DEFAULT_TAB_LABEL = "Query"
config_mock.MAX_CELL_LENGTH = 300
config_mock.MAX_QUERY_TABS = 10
config_mock.MAX_ROWS_LIMIT = 1000
config_mock.QUERY_INPUT_HEIGHT = 150
config_mock.RESULT_PAGE_SIZE = 100
config_mock.RESULT_ROWS_PER_FRAME = 20
sys.modules["config"] = config_mock

# Mock other dependencies
sys.modules["database"] = MagicMock()
sys.modules["icon_manager"] = MagicMock()

import components.query_interface as qi_mod  # noqa: E402
from components.query_interface import QueryTabState, TabbedQueryInterface  # noqa: E402
from query_results import QueryPreview, StoredQueryResult  # noqa: E402

# Force real values on the imported module
qi_mod.DEFAULT_TAB_LABEL = "Query"
qi_mod.MAX_CELL_LENGTH = 300
qi_mod.MAX_QUERY_TABS = 10
qi_mod.QUERY_INPUT_HEIGHT = 150
qi_mod.RESULT_PAGE_SIZE = 100
qi_mod.RESULT_ROWS_PER_FRAME = 20
qi_mod.mvTable_SizingFixedFit = 0

# Alias for patch with create=True (star-import names don't exist on the module)
_P = "components.query_interface"


def _patch(name, **kwargs):
    """Patch a star-imported DPG function on the query_interface module."""
    return patch(f"{_P}.{name}", create=True, **kwargs)


def _make_interface(theme_manager="DEFAULT", async_worker=None):
    """Create a TabbedQueryInterface with mocked dependencies.

    Always passes a MagicMock theme_manager to __init__ so that
    _setup_table_theme never calls the real DPG theme() context manager.
    After construction, overrides theme_manager to the requested value.
    """
    if theme_manager == "DEFAULT":
        theme_manager = MagicMock()
    pool = MagicMock()
    pool.is_configured = True
    db = MagicMock()
    iface = TabbedQueryInterface(
        pool,
        db,
        theme_manager=MagicMock(),
        async_worker=async_worker,
    )
    iface.theme_manager = theme_manager
    return iface


def _make_state(tab_id=0, label="Query 1"):
    """Create a QueryTabState for testing."""
    return QueryTabState(
        tab_id=tab_id,
        label=label,
        tab_tag=f"query_tab_{tab_id}",
        input_tag=f"query_input_{tab_id}",
        run_btn_tag=f"run_query_btn_{tab_id}",
        save_btn_tag=f"save_json_btn_{tab_id}",
        resizer_tag=f"query_resizer_{tab_id}",
        results_window_tag=f"results_window_{tab_id}",
    )


class TestMakeRenameCallback(unittest.TestCase):
    """Test _make_rename_callback returns a callable that invokes _show_rename_modal."""

    def test_callback_calls_show_rename_modal(self):
        iface = _make_interface()
        with patch.object(iface, "_show_rename_modal") as mock_show:
            cb = iface._make_rename_callback(42)
            cb("sender", "data")
            mock_show.assert_called_once_with(42)


class TestShowRenameModal(unittest.TestCase):
    """Test _show_rename_modal creates the modal UI correctly."""

    def test_noop_when_tab_missing(self):
        iface = _make_interface()
        # Should not raise when tab_id not in _tabs
        iface._show_rename_modal(999)

    @_patch("focus_item")
    @_patch("bind_item_theme")
    @_patch("add_button")
    @_patch("group")
    @_patch("add_input_text")
    @_patch("window")
    @_patch("delete_item")
    @_patch("does_item_exist", return_value=False)
    @_patch("get_viewport_height", return_value=800)
    @_patch("get_viewport_width", return_value=1200)
    def test_creates_modal_window(
        self,
        _vw,
        _vh,
        _exists,
        _del,
        mock_window,
        mock_input,
        _group,
        _btn,
        _bind,
        mock_focus,
    ):
        iface = _make_interface()
        state = _make_state(tab_id=3, label="My Tab")
        iface._tabs[3] = state

        iface._show_rename_modal(3)

        # Window created with correct tag and centered position
        mock_window.assert_called_once()
        kw = mock_window.call_args[1]
        self.assertEqual(kw["tag"], "rename_modal_3")
        self.assertTrue(kw["modal"])
        self.assertEqual(kw["pos"], [450, 350])

        # Input pre-filled with current label
        mock_input.assert_called_once()
        input_kw = mock_input.call_args[1]
        self.assertEqual(input_kw["tag"], "rename_input_3")
        self.assertEqual(input_kw["default_value"], "My Tab")
        self.assertTrue(input_kw["on_enter"])

        # Focus set on input
        mock_focus.assert_called_once_with("rename_input_3")

    @_patch("focus_item")
    @_patch("bind_item_theme")
    @_patch("add_button")
    @_patch("group")
    @_patch("add_input_text")
    @_patch("window")
    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    @_patch("get_viewport_height", return_value=800)
    @_patch("get_viewport_width", return_value=1200)
    def test_deletes_existing_modal_before_creating(
        self,
        _vw,
        _vh,
        _exists,
        mock_del,
        _win,
        _input,
        _group,
        _btn,
        _bind,
        _focus,
    ):
        iface = _make_interface()
        state = _make_state(tab_id=1)
        iface._tabs[1] = state

        iface._show_rename_modal(1)

        mock_del.assert_called_once_with("rename_modal_1")

    @_patch("focus_item")
    @_patch("bind_item_theme")
    @_patch("add_button")
    @_patch("group")
    @_patch("add_input_text")
    @_patch("window")
    @_patch("delete_item")
    @_patch("does_item_exist", return_value=False)
    @_patch("get_viewport_height", return_value=800)
    @_patch("get_viewport_width", return_value=1200)
    def test_applies_themes_when_theme_manager_present(
        self,
        _vw,
        _vh,
        _exists,
        _del,
        _win,
        _input,
        _group,
        _btn,
        mock_bind,
        _focus,
    ):
        tm = MagicMock()
        tm.get_theme.side_effect = lambda name: f"theme_{name}"
        iface = _make_interface(theme_manager=tm)
        state = _make_state(tab_id=0)
        iface._tabs[0] = state

        iface._show_rename_modal(0)

        mock_bind.assert_any_call("rename_input_0", "theme_connection_input")
        mock_bind.assert_any_call("rename_ok_0", "theme_button_primary")
        mock_bind.assert_any_call("rename_cancel_0", "theme_button_secondary")

    @_patch("focus_item")
    @_patch("bind_item_theme")
    @_patch("add_button")
    @_patch("group")
    @_patch("add_input_text")
    @_patch("window")
    @_patch("delete_item")
    @_patch("does_item_exist", return_value=False)
    @_patch("get_viewport_height", return_value=800)
    @_patch("get_viewport_width", return_value=1200)
    def test_no_bind_item_theme_without_theme_manager(
        self,
        _vw,
        _vh,
        _exists,
        _del,
        _win,
        _input,
        _group,
        _btn,
        mock_bind,
        _focus,
    ):
        iface = _make_interface(theme_manager=None)
        state = _make_state(tab_id=0)
        iface._tabs[0] = state

        iface._show_rename_modal(0)

        mock_bind.assert_not_called()


class TestApplyRename(unittest.TestCase):
    """Test _apply_rename updates state and tab label."""

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    @_patch("configure_item")
    @_patch("get_value", return_value="New Name")
    def test_renames_tab(self, _get, mock_cfg, _exists, _del):
        iface = _make_interface()
        state = _make_state(tab_id=5, label="Query 6")
        iface._tabs[5] = state

        iface._apply_rename(5)

        self.assertEqual(state.label, "New Name")
        mock_cfg.assert_called_once_with("query_tab_5", label="New Name")

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    @_patch("configure_item")
    @_patch("get_value", return_value="  Trimmed  ")
    def test_trims_whitespace(self, _get, mock_cfg, _exists, _del):
        iface = _make_interface()
        state = _make_state(tab_id=0, label="Old")
        iface._tabs[0] = state

        iface._apply_rename(0)

        self.assertEqual(state.label, "Trimmed")
        mock_cfg.assert_called_once_with("query_tab_0", label="Trimmed")

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    @_patch("configure_item")
    @_patch("get_value", return_value="   ")
    def test_empty_input_keeps_old_label(self, _get, mock_cfg, _exists, _del):
        iface = _make_interface()
        state = _make_state(tab_id=0, label="Keep Me")
        iface._tabs[0] = state

        iface._apply_rename(0)

        self.assertEqual(state.label, "Keep Me")
        mock_cfg.assert_not_called()

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    @_patch("configure_item")
    @_patch("get_value", return_value="X")
    def test_deletes_modal_after_rename(self, _get, _cfg, _exists, mock_del):
        iface = _make_interface()
        state = _make_state(tab_id=2)
        iface._tabs[2] = state

        iface._apply_rename(2)

        mock_del.assert_called_once_with("rename_modal_2")

    def test_noop_when_tab_missing(self):
        iface = _make_interface()
        iface._apply_rename(999)


class TestCancelRename(unittest.TestCase):
    """Test _cancel_rename deletes the modal."""

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=True)
    def test_deletes_modal(self, _exists, mock_del):
        iface = _make_interface()
        iface._cancel_rename(7)
        mock_del.assert_called_once_with("rename_modal_7")

    @_patch("delete_item")
    @_patch("does_item_exist", return_value=False)
    def test_noop_when_modal_missing(self, _exists, mock_del):
        iface = _make_interface()
        iface._cancel_rename(7)
        mock_del.assert_not_called()


class TestCloseTabStateCleanup(unittest.TestCase):
    """Test _close_tab_state cleans up popup and rename modal."""

    @_patch("delete_item")
    @_patch("does_item_exist")
    def test_cleans_up_popup_and_modal(self, mock_exists, mock_del):
        iface = _make_interface()
        state = _make_state(tab_id=4)
        iface._tabs[4] = state

        mock_exists.return_value = True

        iface._close_tab_state(4)

        mock_del.assert_any_call("tab_ctx_4")
        mock_del.assert_any_call("rename_modal_4")
        mock_del.assert_any_call("query_tab_4")
        self.assertNotIn(4, iface._tabs)

    @_patch("delete_item")
    @_patch("does_item_exist")
    def test_skips_nonexistent_items(self, mock_exists, mock_del):
        iface = _make_interface()
        state = _make_state(tab_id=1)
        iface._tabs[1] = state

        def exists_side_effect(tag):
            return tag == "query_tab_1"

        mock_exists.side_effect = exists_side_effect

        iface._close_tab_state(1)

        mock_del.assert_called_once_with("query_tab_1")

    def test_noop_for_unknown_tab(self):
        iface = _make_interface()
        iface._close_tab_state(999)


class TestMakeApplyAndCancelRenameCallbacks(unittest.TestCase):
    """Test the callback factory methods."""

    def test_make_apply_rename_returns_callable(self):
        iface = _make_interface()
        cb = iface._make_apply_rename(1)
        self.assertTrue(callable(cb))

    def test_make_cancel_rename_returns_callable(self):
        iface = _make_interface()
        cb = iface._make_cancel_rename(1)
        self.assertTrue(callable(cb))

    def test_apply_callback_delegates(self):
        iface = _make_interface()
        with patch.object(iface, "_apply_rename") as mock:
            cb = iface._make_apply_rename(3)
            cb("s", "d")
            mock.assert_called_once_with(3)

    def test_cancel_callback_delegates(self):
        iface = _make_interface()
        with patch.object(iface, "_cancel_rename") as mock:
            cb = iface._make_cancel_rename(3)
            cb("s", "d")
            mock.assert_called_once_with(3)


class TestResizeMouseDown(unittest.TestCase):
    """Test _on_resize_mouse_down sets drag state when hovering resizer."""

    @_patch("get_mouse_pos", return_value=(100, 300))
    @_patch("is_item_hovered", return_value=True)
    @_patch("does_item_exist", return_value=True)
    def test_starts_drag_when_hovered(self, _exists, _hovered, _mouse):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        state.input_height = 150
        iface._tabs[0] = state

        iface._on_resize_mouse_down("sender", None)

        self.assertEqual(iface._resizing_tab_id, 0)
        self.assertEqual(iface._resize_start_y, 300)
        self.assertEqual(iface._resize_start_height, 150)

    @_patch("is_item_hovered", return_value=False)
    @_patch("does_item_exist", return_value=True)
    def test_no_drag_when_not_hovered(self, _exists, _hovered):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        iface._tabs[0] = state

        iface._on_resize_mouse_down("sender", None)

        self.assertIsNone(iface._resizing_tab_id)

    def test_no_drag_when_no_tabs(self):
        iface = _make_interface()
        iface._on_resize_mouse_down("sender", None)
        self.assertIsNone(iface._resizing_tab_id)


class TestResizeMouseUp(unittest.TestCase):
    """Test _on_resize_mouse_up clears drag state."""

    def test_clears_resizing_tab(self):
        iface = _make_interface()
        iface._resizing_tab_id = 5

        iface._on_resize_mouse_up("sender", None)

        self.assertIsNone(iface._resizing_tab_id)


class TestUpdateResize(unittest.TestCase):
    """Test update_resize applies height changes during drag."""

    @_patch("configure_item")
    @_patch("bind_item_theme")
    @_patch("does_item_exist", return_value=True)
    @_patch("get_mouse_pos", return_value=(100, 350))
    def test_resizes_input_on_drag(self, _mouse, _exists, _bind, mock_cfg):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        state.input_height = 150
        iface._tabs[0] = state
        iface._resize_handlers_ready = True
        iface._resizing_tab_id = 0
        iface._resize_start_y = 300
        iface._resize_start_height = 150

        iface.update_resize()

        # delta = 350 - 300 = 50, new height = 150 + 50 = 200
        mock_cfg.assert_called_with(state.input_tag, height=200)
        self.assertEqual(state.input_height, 200)

    @_patch("configure_item")
    @_patch("bind_item_theme")
    @_patch("does_item_exist", return_value=True)
    @_patch("get_mouse_pos", return_value=(100, 10))
    def test_clamps_to_min_height(self, _mouse, _exists, _bind, mock_cfg):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        state.input_height = 150
        iface._tabs[0] = state
        iface._resize_handlers_ready = True
        iface._resizing_tab_id = 0
        iface._resize_start_y = 300
        iface._resize_start_height = 150

        iface.update_resize()

        # delta = 10 - 300 = -290, clamped to MIN_QUERY_INPUT_HEIGHT (80)
        mock_cfg.assert_called_with(
            state.input_tag, height=qi_mod.MIN_QUERY_INPUT_HEIGHT
        )

    @_patch("configure_item")
    @_patch("bind_item_theme")
    @_patch("does_item_exist", return_value=True)
    @_patch("get_mouse_pos", return_value=(100, 900))
    def test_clamps_to_max_height(self, _mouse, _exists, _bind, mock_cfg):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        state.input_height = 150
        iface._tabs[0] = state
        iface._resize_handlers_ready = True
        iface._resizing_tab_id = 0
        iface._resize_start_y = 300
        iface._resize_start_height = 150

        iface.update_resize()

        # delta = 900 - 300 = 600, clamped to MAX_QUERY_INPUT_HEIGHT (600)
        mock_cfg.assert_called_with(
            state.input_tag, height=qi_mod.MAX_QUERY_INPUT_HEIGHT
        )

    @_patch("bind_item_theme")
    @_patch("does_item_exist", return_value=True)
    def test_noop_when_not_dragging(self, _exists, mock_bind):
        iface = _make_interface()
        state = _make_state(tab_id=0)
        iface._tabs[0] = state
        iface._resize_handlers_ready = True

        iface.update_resize()
        iface.update_resize()

        mock_bind.assert_not_called()

    def test_clears_state_when_tab_gone(self):
        iface = _make_interface(theme_manager=None)
        iface._resize_handlers_ready = True
        iface._resizing_tab_id = 99

        iface.update_resize()

        self.assertIsNone(iface._resizing_tab_id)


class TestQueryPerformanceHelpers(unittest.TestCase):
    """Regression coverage for query request and result-size optimizations."""

    @patch("query_results.MAX_ROWS_LIMIT", 1000)
    @patch("query_results.RESULT_PAGE_SIZE", 100)
    def test_execute_query_reuses_result_column_types(self):
        iface = _make_interface()
        uint_type = MagicMock()
        uint_type.name = "UInt64"
        string_type = MagicMock()
        string_type.name = "String"
        result = MagicMock(
            column_names=("id", "name"),
            column_types=(uint_type, string_type),
            source=None,
            result_rows=[(1, "one")],
        )
        iface.connection_pool.execute_query.return_value = result

        token = object()
        payload = iface._execute_query_task(3, "SELECT id, name FROM events", token)

        self.assertEqual(
            payload.preview.column_types, {"id": "UInt64", "name": "String"}
        )
        self.assertEqual(payload.preview.rows, ((1, "one"),))
        iface.connection_pool.execute_query.assert_called_once_with(
            3, "SELECT id, name FROM events", token=token, streaming=True
        )
        iface.db_manager.get_table_columns.assert_not_called()

    @_patch("configure_item")
    @_patch("does_item_exist", return_value=True)
    def test_first_page_precedes_export_and_completion_keeps_the_grid(
        self, _exists, configure
    ):
        iface = _make_interface()
        state = _make_state()
        state.query_running = True
        iface._tabs[0] = state
        token = object()
        first_page = QueryPreview(("id",), {"id": "UInt64"}, ((1,),))
        result = StoredQueryResult(
            QueryPreview(("id",), {"id": "UInt64"}, ((1,), (2,))), 2
        )

        with (
            patch.object(iface, "_render_result_page") as render,
            patch.object(iface, "_update_result_pager") as update,
        ):
            iface._on_query_preview(0, first_page, token)
            assert state.preview is first_page and state.query_result is None
            assert state.query_running
            configure.assert_not_called()
            iface._on_query_done(0, result, token)

        render.assert_called_once_with(0)
        update.assert_called_once_with(state)
        configure.assert_called_once_with(state.save_btn_tag, show=True)
        assert state.query_result is result and not state.query_running

    def test_default_limit_applies_to_cte_select(self):
        query = "WITH recent AS (SELECT * FROM events) SELECT * FROM recent"

        limited = TabbedQueryInterface._add_default_limit(query)

        self.assertEqual(limited, f"{query} LIMIT 100")

    def test_default_limit_does_not_modify_non_select(self):
        query = "INSERT INTO events VALUES (1)"

        self.assertEqual(TabbedQueryInterface._add_default_limit(query), query)

    @_patch("set_item_width")
    @_patch("configure_item")
    @_patch("add_table_column")
    @_patch("bind_item_theme")
    @_patch("add_table")
    def test_results_table_enables_row_clipping(
        self, add_table, _bind_theme, _add_column, _configure, _set_width
    ):
        iface = _make_interface()
        state = _make_state()

        iface._setup_results_table(state, ["id"])

        self.assertTrue(add_table.call_args.kwargs["clipper"])

    @_patch("set_value")
    @_patch("configure_item")
    @_patch("add_text")
    @_patch("add_button")
    @_patch("add_group")
    @_patch("does_item_exist", return_value=False)
    def test_result_page_caps_display_and_keeps_full_export(
        self, _exists, _add_group, _add_button, _add_text, _configure, set_value
    ):
        iface = _make_interface(theme_manager=None, async_worker=MagicMock())
        state = _make_state(tab_id=2)
        state.preview = QueryPreview(
            ("id",), {"id": "UInt64"}, tuple((i,) for i in range(1000))
        )
        state.query_result = StoredQueryResult(state.preview, 1500)
        iface._tabs[2] = state

        with (
            patch.object(iface, "_hide_loading"),
            patch.object(iface, "_setup_results_table"),
            patch.object(iface, "_queue_result_rows_chunk") as queue_chunk,
        ):
            iface._render_result_page(2)

        self.assertEqual(len(state.preview.rows), 1000)
        queued_rows = queue_chunk.call_args.args[2]
        self.assertEqual(len(queued_rows), qi_mod.RESULT_PAGE_SIZE)
        warning = [call.args[1] for call in set_value.call_args_list]
        self.assertTrue(any("capped at 1,000 of 1,500" in text for text in warning))

    @_patch("add_input_text")
    @_patch("add_selectable")
    @_patch("table_row")
    @_patch("does_item_exist", return_value=True)
    def test_result_chunk_uses_lightweight_selectable_cells(
        self, _exists, _table_row, add_selectable, add_input_text
    ):
        iface = _make_interface(async_worker=MagicMock())
        state = _make_state(tab_id=1)
        state.current_table_tag = "result_table"
        state.render_generation = 3
        iface._tabs[1] = state
        rows = [(1, "a"), (2, "b")]

        iface._render_result_rows_chunk(1, 3, rows, 0, 0)

        self.assertEqual(add_selectable.call_count, 4)
        add_input_text.assert_not_called()
        iface.async_worker.post_ui.assert_not_called()

    @_patch("add_selectable")
    @_patch("does_item_exist", return_value=True)
    def test_stale_result_chunk_is_discarded(self, _exists, add_selectable):
        iface = _make_interface(async_worker=MagicMock())
        state = _make_state(tab_id=1)
        state.current_table_tag = "result_table"
        state.render_generation = 4
        iface._tabs[1] = state

        iface._render_result_rows_chunk(1, 3, [(1,)], 0, 0)

        add_selectable.assert_not_called()

    def test_display_values_are_truncated_but_copy_value_can_remain_full(self):
        value = "x" * (qi_mod.MAX_CELL_LENGTH + 20)

        formatted = TabbedQueryInterface._format_cell_value(value)

        self.assertEqual(len(formatted), qi_mod.MAX_CELL_LENGTH)
        self.assertTrue(formatted.endswith("..."))


if __name__ == "__main__":
    unittest.main(verbosity=2)
