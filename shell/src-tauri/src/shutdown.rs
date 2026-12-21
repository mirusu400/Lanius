//! Coordinate native close requests with the webview's final workspace save.

#[cfg(target_os = "macos")]
pub const QUIT_MENU_ID: &str = "lanius-quit";

#[cfg(target_os = "macos")]
pub fn menu(app: &tauri::AppHandle) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    use tauri::menu::{Menu, MenuItem, MenuItemKind, PredefinedMenuItem};

    let menu = Menu::default(app)?;
    let quit_text = PredefinedMenuItem::quit(app, None)?.text()?;
    // The default macOS Quit item calls NSApplication.terminate directly,
    // bypassing the runtime's cancellable ExitRequested event. Replace that
    // item in the default menu while retaining native editing/window items.
    for item in menu.items()? {
        if let MenuItemKind::Submenu(submenu) = item {
            for (index, child) in submenu.items()?.into_iter().enumerate() {
                if let MenuItemKind::Predefined(predefined) = child {
                    if predefined.text()? == quit_text {
                        let quit = MenuItem::with_id(
                            app,
                            QUIT_MENU_ID,
                            &quit_text,
                            true,
                            Some("CmdOrCtrl+Q"),
                        )?;
                        submenu.remove_at(index)?;
                        submenu.insert(&quit, index)?;
                    }
                }
            }
        }
    }
    Ok(menu)
}

use std::time::{Duration, Instant};

/// How long the UI may hold a close request before another Close/Quit
/// overrides it. Longer than the UI's own save timeout, so a working UI
/// always gets to report its failure first.
pub const FORCE_AFTER: Duration = Duration::from_secs(20);

#[derive(Default)]
pub struct Shutdown {
    ui_ready: bool,
    requested: bool,
    requested_at: Option<Instant>,
    confirming: bool,
    finishing: bool,
    exit_cleanup: ExitCleanup,
    pub approved: bool,
}

/// What an approved exit request should do about stopping the project.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum ExitCleanup {
    /// Nothing has stopped the project on the way out yet: stop it off the
    /// main thread and ask to exit again afterwards.
    #[default]
    Start,
    /// That stop is still running; it asks to exit when it is done.
    Wait,
    /// The project is stopped; let the app exit.
    Done,
}

impl Shutdown {
    pub fn is_exiting(&self) -> bool {
        self.approved || self.finishing || self.exit_cleanup != ExitCleanup::Start
    }

    /// A request made during startup is delivered when the UI registers.
    pub fn request(&mut self) -> bool {
        if self.requested || self.is_exiting() {
            return false;
        }
        self.requested = true;
        self.requested_at = Some(Instant::now());
        self.ui_ready
    }

    /// A repeated close request after the UI has held the first one for
    /// FORCE_AFTER. A hung webview or a save that keeps failing must not
    /// leave the window impossible to close.
    pub fn force_due(&self, now: Instant) -> bool {
        self.requested
            && !self.is_exiting()
            && !self.confirming
            && self
                .requested_at
                .is_some_and(|at| now.saturating_duration_since(at) >= FORCE_AFTER)
    }

    pub fn ready(&mut self) -> bool {
        self.ui_ready = true;
        // Once the app is stopping on its way out the window is hidden;
        // a reloaded page must not bring it back with a save prompt.
        self.requested && !self.is_exiting()
    }

    pub fn hold_for_confirmation(&mut self) {
        if self.requested && !self.is_exiting() {
            self.confirming = true;
        }
    }

    pub fn cancel(&mut self) -> Result<(), String> {
        if self.is_exiting() {
            return Err("the engine is already shutting down".to_string());
        }
        self.requested = false;
        self.requested_at = None;
        self.confirming = false;
        Ok(())
    }

    pub fn begin_finish(&mut self) -> Result<(), String> {
        if !self.requested || self.is_exiting() {
            return Err("no pending close request".to_string());
        }
        self.finishing = true;
        Ok(())
    }

    pub fn finish_failed(&mut self) {
        self.finishing = false;
    }

    /// Called for each approved exit request. Stopping the engine can take
    /// over a second when it does not answer, which must not freeze the
    /// window, so the first request starts that stop elsewhere and is held.
    pub fn begin_exit_cleanup(&mut self) -> ExitCleanup {
        match self.exit_cleanup {
            ExitCleanup::Start if self.finishing => ExitCleanup::Wait,
            ExitCleanup::Start => {
                self.exit_cleanup = ExitCleanup::Wait;
                ExitCleanup::Start
            }
            step => step,
        }
    }

    pub fn exit_cleanup_done(&mut self) {
        self.approved = true;
        self.exit_cleanup = ExitCleanup::Done;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn closing_during_startup_waits_for_the_ui() {
        let mut shutdown = Shutdown::default();
        assert!(!shutdown.request());
        assert!(!shutdown.approved);
        assert!(shutdown.ready());
        assert!(!shutdown.request());
    }

    #[test]
    fn repeated_requests_do_not_start_multiple_saves() {
        let mut shutdown = Shutdown::default();
        assert!(!shutdown.ready());
        assert!(shutdown.request());
        assert!(!shutdown.request());
        shutdown.cancel().unwrap();
        assert!(shutdown.request());
    }

    #[test]
    fn cleanup_only_starts_once_after_a_close_request() {
        let mut shutdown = Shutdown::default();
        assert!(shutdown.begin_finish().is_err());
        shutdown.request();
        shutdown.begin_finish().unwrap();
        assert!(shutdown.begin_finish().is_err());
        assert!(shutdown.cancel().is_err());
        assert!(!shutdown.ready());
        assert!(!shutdown.approved);
        shutdown.finish_failed();
        shutdown.begin_finish().unwrap();
    }

    #[test]
    fn a_stuck_close_request_can_be_forced_later() {
        let mut shutdown = Shutdown::default();
        let later = Instant::now() + FORCE_AFTER;
        assert!(!shutdown.force_due(later));
        shutdown.request();
        assert!(!shutdown.force_due(Instant::now()));
        assert!(shutdown.force_due(later + Duration::from_millis(1)));
        // Returning to the project resets the clock.
        shutdown.cancel().unwrap();
        assert!(!shutdown.force_due(later));
        // Cleanup that is already running is left to finish.
        shutdown.request();
        shutdown.begin_finish().unwrap();
        assert!(!shutdown.force_due(Instant::now() + FORCE_AFTER * 2));
    }

    #[test]
    fn the_project_is_stopped_once_on_the_way_out() {
        let mut shutdown = Shutdown::default();
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Start);
        // Another exit request while that stop runs is held as well.
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Wait);
        shutdown.exit_cleanup_done();
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Done);
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Done);
    }

    #[test]
    fn a_reloaded_page_does_not_reopen_the_window_on_the_way_out() {
        let mut shutdown = Shutdown::default();
        shutdown.request();
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Start);
        assert!(!shutdown.ready());
        assert!(!shutdown.request());
        assert!(shutdown.cancel().is_err());
        assert!(shutdown.begin_finish().is_err());
        assert!(!shutdown.force_due(Instant::now() + FORCE_AFTER * 2));
        assert!(shutdown.is_exiting());
        shutdown.exit_cleanup_done();
        assert!(shutdown.is_exiting());
    }

    #[test]
    fn an_exit_request_waits_for_normal_close_cleanup() {
        let mut shutdown = Shutdown::default();
        shutdown.request();
        assert!(!shutdown.is_exiting());
        shutdown.begin_finish().unwrap();
        assert!(shutdown.is_exiting());
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Wait);
        shutdown.exit_cleanup_done();
        assert!(shutdown.approved);
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Done);
    }

    #[test]
    fn a_failed_normal_close_allows_fallback_cleanup() {
        let mut shutdown = Shutdown::default();
        shutdown.request();
        shutdown.begin_finish().unwrap();
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Wait);
        shutdown.finish_failed();
        assert!(!shutdown.is_exiting());
        assert_eq!(shutdown.begin_exit_cleanup(), ExitCleanup::Start);
    }

    #[test]
    fn repeated_quit_cannot_discard_while_waiting_for_a_save_decision() {
        let mut shutdown = Shutdown::default();
        shutdown.ready();
        assert!(shutdown.request());
        shutdown.hold_for_confirmation();
        assert!(!shutdown.force_due(Instant::now() + FORCE_AFTER * 2));
        assert!(!shutdown.request());
        shutdown.cancel().unwrap();
        assert!(shutdown.request());
        assert!(shutdown.force_due(Instant::now() + FORCE_AFTER * 2));
    }
}
