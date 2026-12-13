// The app's updates, by Tauri's updater: the release's latest.json names each platform's bundle and its signature
// by the release's update key (desktop/package.py, the desktop release workflow); a bundle that does not verify is
// never installed. The page decides when to check (mallard_gui/update.py: at launch at most once a day, unless
// Settings turns it off) and asks through the bridge; a found update downloads at once and installs as the app
// quits, or on Restart to Update once the page has saved or let go of its edits. Never under a running server:
// it would replace the files the server imports as it goes.
use std::sync::Mutex;

use serde_json::{json, Value};
use tauri::{AppHandle, Manager, Runtime};
use tauri_plugin_updater::{Update, UpdaterExt};

/// The public half of the release's update key, from the build's environment: a build without one checks but
/// never installs, and says where the new version is.
pub const PUBKEY: Option<&str> = option_env!("TAURI_UPDATER_PUBKEY");
pub const RELEASES: &str = "https://github.com/MatthewBonanni/mallard-gui/releases/latest";

#[derive(Default)]
pub struct Pending {
    update: Mutex<Option<Update>>,
    bytes: Mutex<Option<Vec<u8>>>,
    pub restart: std::sync::atomic::AtomicBool,
}

pub fn plugin<R: Runtime>() -> tauri::plugin::TauriPlugin<R, tauri_plugin_updater::Config> {
    let mut builder = tauri_plugin_updater::Builder::new();
    if let Some(key) = PUBKEY.filter(|k| !k.is_empty()) {
        builder = builder.pubkey(key);
    }
    builder.build()
}

/// What a check found, for the page: {status: current | available | error, version, message}.
pub fn answer(found: Result<Option<String>, String>) -> Value {
    match found {
        Ok(None) => json!({"status": "current"}),
        Ok(Some(version)) if PUBKEY.is_some_and(|k| !k.is_empty()) => {
            json!({"status": "available", "version": version})
        }
        Ok(Some(version)) => json!({
            "status": "error",
            "version": version,
            "message": format!(
                "Mallard {version} is available, but this build cannot install updates. Download it from {RELEASES}"
            ),
        }),
        Err(e) => json!({"status": "error", "message": e}),
    }
}

/// Check the release; an update found starts downloading, to install as the app quits.
pub async fn check<R: Runtime>(app: &AppHandle<R>) -> Result<Option<String>, String> {
    let update = app
        .updater()
        .map_err(|e| e.to_string())?
        .check()
        .await
        .map_err(|e| e.to_string())?;
    let Some(update) = update else {
        return Ok(None);
    };
    let version = update.version.clone();
    let pending = app.state::<Pending>();
    let known = pending
        .update
        .lock()
        .unwrap()
        .as_ref()
        .map(|u| u.version.clone());
    if known.as_deref() != Some(version.as_str()) && PUBKEY.is_some_and(|k| !k.is_empty()) {
        *pending.update.lock().unwrap() = Some(update.clone());
        *pending.bytes.lock().unwrap() = None;
        let app = app.clone();
        tauri::async_runtime::spawn(async move {
            if let Ok(bytes) = update.download(|_, _| {}, || {}).await {
                *app.state::<Pending>().bytes.lock().unwrap() = Some(bytes);
            }
        });
    }
    Ok(Some(version))
}

/// As the app exits: the downloaded update, if any, replaces the app; on Restart to Update, one still
/// downloading is waited for, and the new app starts.
pub fn install_at_exit<R: Runtime>(app: &AppHandle<R>) {
    let pending = app.state::<Pending>();
    let restart = pending.restart.load(std::sync::atomic::Ordering::SeqCst);
    let Some(update) = pending.update.lock().unwrap().clone() else {
        return;
    };
    let mut bytes = pending.bytes.lock().unwrap().take();
    if bytes.is_none() && restart {
        bytes = tauri::async_runtime::block_on(update.download(|_, _| {}, || {})).ok();
    }
    let Some(bytes) = bytes else {
        return;
    };
    match update.install(bytes) {
        Ok(()) if restart => tauri::process::restart(&app.env()),
        Ok(()) => {}
        Err(e) => eprintln!("mallard: the update to {}: {e}", update.version),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_page_hears_up_to_date_an_update_or_why_not() {
        assert_eq!(answer(Ok(None))["status"], "current");
        assert_eq!(answer(Err("offline".into()))["message"], "offline");
        let found = answer(Ok(Some("0.3.0".into())));
        if PUBKEY.is_some_and(|k| !k.is_empty()) {
            assert_eq!(found, json!({"status": "available", "version": "0.3.0"}));
        } else {
            assert_eq!(found["status"], "error");
            assert!(found["message"].as_str().unwrap().contains(RELEASES));
        }
    }
}
