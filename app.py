"""Main application class for ClickHouse Client."""

import logging

from dearpygui.dearpygui import *

from async_worker import AsyncWorker
from components import StatusManager
from components.connection_manager import ConnectionManager
from components.credentials_ui import CredentialsUI
from components.query_interface import TabbedQueryInterface
from components.table_browser_ui import TableBrowserUI
from components.ui_layout import UILayout
from config import MAIN_WINDOW_HEIGHT, MAIN_WINDOW_WIDTH
from credentials_manager import CredentialsManager
from data_explorer import TabbedExplorerInterface
from database import ConnectionPool, DatabaseManager
from icon_manager import icon_manager
from theme_manager import ThemeManager
from utils import UIHelpers

logger = logging.getLogger(__name__)


class ClickHouseClientApp:
    """Main application class that orchestrates all components."""

    def __init__(self):
        """Initialize application components."""
        # Initialize DearPyGUI first
        create_context()
        create_viewport(
            title=f"{icon_manager.get('database')} Clicky",
            width=MAIN_WINDOW_WIDTH,
            height=MAIN_WINDOW_HEIGHT,
        )

        # Initialize theme manager and apply global theme
        self.theme_manager = ThemeManager()
        self.theme_manager.apply_global_theme()

        # Reusable database workers deliver UI callbacks to the render loop.
        self.async_worker = AsyncWorker()

        # Components
        self.db_manager = DatabaseManager()
        self.credentials_manager = CredentialsManager()

        # Initialize connection manager
        self.connection_manager = ConnectionManager(
            self.db_manager,
            self.credentials_manager,
            self.theme_manager,
            self.async_worker,
        )

        # Initialize credentials UI
        self.credentials_ui = CredentialsUI(
            self.credentials_manager, self.connection_manager, self.theme_manager
        )

        # Set up credentials UI callback
        self.credentials_ui.on_credentials_saved = self._handle_credentials_saved

        self.table_browser_ui = TableBrowserUI(
            self.db_manager,
            self.credentials_manager,
            self.theme_manager,
            self.connection_manager,
            self.async_worker,
        )

        self.connection_pool = ConnectionPool()
        self.tabbed_query_interface = TabbedQueryInterface(
            connection_pool=self.connection_pool,
            db_manager=self.db_manager,
            theme_manager=self.theme_manager,
            async_worker=self.async_worker,
        )

        self.tabbed_explorer = TabbedExplorerInterface(
            db_manager=self.db_manager,
            theme_manager=self.theme_manager,
            async_worker=self.async_worker,
        )

        # Initialize UI Layout with required components
        self.ui_layout = UILayout(self.theme_manager, self.table_browser_ui)

        # Set up callbacks for connection manager
        self.connection_manager.on_connect_success = self._handle_connect_success
        self.connection_manager.on_connect_failure = (
            self.table_browser_ui.handle_connect_failure
        )

        # Initialize status manager with theme
        StatusManager.set_theme_manager(self.theme_manager)

        # Set up callbacks
        self.table_browser_ui.set_double_click_callback(self.tabbed_explorer.open_tab)
        self.table_browser_ui.connection_callback = (
            self.connection_manager.connect_callback
        )
        self.tabbed_query_interface.set_status_callback(StatusManager.show_status)
        self.tabbed_explorer.set_status_callback(StatusManager.show_status)

    def setup_ui(self):
        """Setup the main user interface using UI Layout component."""
        # Use the UILayout component to setup the main UI
        self.ui_layout.setup_main_ui(
            show_connection_settings_callback=self.credentials_ui.show_connection_settings_modal,
            connect_callback=self.connection_manager.connect_callback,
        )

        # Connect callbacks after UI is created
        self.ui_layout.connect_callbacks_to_query_interface(self.tabbed_query_interface)

        # Initialize status
        StatusManager.show_status("Not connected", error=True)

    def _handle_connect_success(self):
        """Handle additional tasks after successful connection."""
        try:
            self.table_browser_ui.clear_connection_failure_notice()

            # Configure the connection pool with the current credentials
            params = self.connection_manager.get_connection_parameters()
            if params:
                self.connection_pool.configure(params)

            # Auto-save credentials on successful connection
            self.credentials_ui.save_credentials_callback(None, None)

            # Automatically list tables after successful connection
            self.table_browser_ui.invalidate_table_cache()
            current_search = UIHelpers.safe_get_value("table_search", "")
            self.table_browser_ui.filter_tables_callback(None, current_search)

        except Exception as e:
            logger.debug("Error in connect success handler: %s", e, exc_info=True)

    def _handle_credentials_saved(self):
        """Handle tasks after credentials are saved."""
        try:
            # Update the connections list in the table browser UI
            self.table_browser_ui.show_saved_connections()
        except Exception as e:
            logger.debug("Error in credentials saved handler: %s", e, exc_info=True)

    def run(self):
        """Run the application."""
        self.setup_ui()

        setup_dearpygui()
        show_viewport()

        # Use connection manager for auto-loading credentials
        self.connection_manager.auto_load_and_connect()

        # Show saved connections in the left panel
        self.table_browser_ui.show_saved_connections()

        # Manual render loop: process async UI callbacks each frame so background
        # threads can safely update the UI without thread-safety issues.
        try:
            while is_dearpygui_running():
                self.async_worker.process_pending()
                self.table_browser_ui.process_pending_filter()
                self.table_browser_ui.process_pending_connection_notice()
                self.ui_layout.splitter.update()
                self.tabbed_query_interface.update_resize()
                self.tabbed_query_interface.poll_closed_tabs()
                self.tabbed_explorer.poll_closed_tabs()
                render_dearpygui_frame()
        finally:
            self.async_worker.shutdown()
            self.connection_pool.close_all()
            self.db_manager.disconnect()
            destroy_context()
