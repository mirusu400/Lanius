//! Explicit, anonymous product analytics for release builds.
//!
//! The webview reports only duration counters and a small feature allowlist.
//! This module owns identity, persistence and the only external request.  It
//! deliberately does not use a vendor SDK: a background retry worker could
//! outlive a Lockdown policy change.

use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::State;
use time::{format_description::well_known::Rfc3339, macros::format_description, OffsetDateTime};

use crate::{
    monitored_product_egress, projects, read_desktop_settings, require_product_egress,
    save_desktop_settings, LOCKDOWN_BLOCKED, UNCONFIRMED,
};

const POSTHOG_ENDPOINT: &str = "https://eu.i.posthog.com/i/v1/analytics/events";
const MAX_PENDING_EVENTS: usize = 256;
const MAX_BATCH_EVENTS: usize = 50;
const MAX_REPORTED_SECONDS: u64 = 300;
const SEND_CANCELLED: &str = "ANALYTICS_SEND_CANCELLED";
const EVENT_TIMESTAMP: &[time::format_description::BorrowedFormatItem<'static>] =
    format_description!("[year]-[month]-[day]T[hour]:[minute]:[second].[subsecond digits:3]Z");

const FEATURES: &[&str] = &[
    "dashboard",
    "proxy",
    "target",
    "issues",
    "replay",
    "fuzzer",
    "decoder",
    "diff",
    "plugins",
    "logger",
    "settings",
    "docs",
];

#[derive(Default)]
pub struct AnalyticsState {
    inner: Mutex<RuntimeState>,
    sending: AtomicBool,
    generation: AtomicU64,
    cancel: tokio::sync::Notify,
}

impl AnalyticsState {
    fn cancel_requests(&self) {
        self.generation.fetch_add(1, Ordering::AcqRel);
        self.cancel.notify_waiters();
    }

    async fn cancelled(&self, generation: u64) {
        loop {
            let notified = self.cancel.notified();
            if self.generation.load(Ordering::Acquire) != generation {
                return;
            }
            notified.await;
        }
    }
}

#[derive(Default)]
struct RuntimeState {
    loaded: bool,
    disk: AnalyticsDisk,
    session_started: bool,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
struct AnalyticsDisk {
    #[serde(default)]
    install_id: String,
    #[serde(default)]
    last_version: Option<String>,
    #[serde(default)]
    pending: Vec<AnalyticsEvent>,
    #[serde(default)]
    usage: UsagePeriod,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
struct AnalyticsEvent {
    event: String,
    uuid: String,
    timestamp: String,
    #[serde(default)]
    properties: serde_json::Map<String, Value>,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
struct UsagePeriod {
    #[serde(default)]
    started_at: Option<String>,
    #[serde(default)]
    app_open_seconds: u64,
    #[serde(default)]
    ui_active_seconds: u64,
    #[serde(default)]
    proxy_active_seconds: u64,
}

#[derive(Serialize)]
pub struct AnalyticsStatus {
    available: bool,
    enabled: bool,
    prompted: bool,
    suspended: bool,
    region: &'static str,
}

struct SendOutcome {
    completed: HashSet<String>,
    retry_later: bool,
}

#[derive(Deserialize)]
struct CaptureResponse {
    results: HashMap<String, CaptureResult>,
}

#[derive(Deserialize)]
struct CaptureResult {
    result: String,
}

struct SendingGuard<'a>(&'a AtomicBool);

impl Drop for SendingGuard<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

fn release_channel() -> &'static str {
    match option_env!("LANIUS_RELEASE_CHANNEL") {
        Some("stable") => "stable",
        Some("nightly") => "nightly",
        _ => "development",
    }
}

fn release_version() -> &'static str {
    option_env!("LANIUS_RELEASE_VERSION").unwrap_or(env!("CARGO_PKG_VERSION"))
}

fn project_token() -> Option<&'static str> {
    if release_channel() == "development" {
        return None;
    }
    option_env!("LANIUS_POSTHOG_TOKEN")
        .map(str::trim)
        .filter(|value| !value.is_empty())
}

fn available() -> bool {
    project_token().is_some()
}

fn analytics_path() -> Result<PathBuf, String> {
    Ok(projects::home()?.join("analytics.json"))
}

fn format_uuid(bytes: &[u8; 16]) -> String {
    format!(
        "{:02x}{:02x}{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
        bytes[8], bytes[9], bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]
    )
}

fn installation_uuid() -> String {
    let mut bytes = [0_u8; 16];
    getrandom::fill(&mut bytes).expect("operating system randomness is unavailable");
    // The persistent pseudonym carries no creation time.
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    format_uuid(&bytes)
}

fn event_uuid() -> String {
    let mut bytes = [0_u8; 16];
    getrandom::fill(&mut bytes).expect("operating system randomness is unavailable");
    // Capture v1 asks for UUIDv7 event IDs. Put the current Unix milliseconds
    // in the first 48 bits, then preserve random version/variant payload bits.
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis()
        .min(u64::MAX.into()) as u64;
    let time = millis.to_be_bytes();
    bytes[..6].copy_from_slice(&time[2..]);
    bytes[6] = (bytes[6] & 0x0f) | 0x70;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    format_uuid(&bytes)
}

fn timestamp() -> String {
    OffsetDateTime::now_utc()
        .format(EVENT_TIMESTAMP)
        .expect("the fixed UTC timestamp format is valid")
}

fn timestamp_shape(value: &str) -> bool {
    value.len() <= 40 && value.ends_with('Z') && OffsetDateTime::parse(value, &Rfc3339).is_ok()
}

fn uuid_shape(value: &str) -> bool {
    value.len() == 36
        && value.bytes().enumerate().all(|(index, byte)| match index {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => byte.is_ascii_hexdigit(),
        })
}

fn short_string(value: Option<&Value>) -> bool {
    value
        .and_then(Value::as_str)
        .is_some_and(|text| text.len() <= 80 && !text.chars().any(char::is_control))
}

fn safe_pending_event(item: &AnalyticsEvent) -> bool {
    if !uuid_shape(&item.uuid) || !timestamp_shape(&item.timestamp) {
        return false;
    }
    let specific: &[&str] = match item.event.as_str() {
        "app_opened" => &[],
        "app_updated" => &["from_version", "to_version"],
        "usage_period" => &[
            "app_open_seconds",
            "ui_active_seconds",
            "proxy_active_seconds",
            "period_started_at",
        ],
        "feature_used" => &["feature"],
        _ => return false,
    };
    let common = ["$geoip_disable", "app_version", "release_channel", "os"];
    if item
        .properties
        .keys()
        .any(|key| !common.contains(&key.as_str()) && !specific.contains(&key.as_str()))
        || item.properties.get("$geoip_disable") != Some(&Value::Bool(true))
        || !short_string(item.properties.get("app_version"))
        || !short_string(item.properties.get("release_channel"))
        || !short_string(item.properties.get("os"))
    {
        return false;
    }
    match item.event.as_str() {
        "app_updated" => {
            short_string(item.properties.get("from_version"))
                && short_string(item.properties.get("to_version"))
        }
        "usage_period" => {
            [
                "app_open_seconds",
                "ui_active_seconds",
                "proxy_active_seconds",
            ]
            .into_iter()
            .all(|key| {
                item.properties
                    .get(key)
                    .and_then(Value::as_u64)
                    .is_some_and(|seconds| seconds <= 7 * 24 * 60 * 60)
            }) && short_string(item.properties.get("period_started_at"))
        }
        "feature_used" => item
            .properties
            .get("feature")
            .and_then(Value::as_str)
            .is_some_and(|feature| FEATURES.contains(&feature)),
        _ => true,
    }
}

fn load_disk(path: &Path) -> AnalyticsDisk {
    let mut disk = match fs::read(path) {
        Ok(data) => serde_json::from_slice(&data).unwrap_or_else(|error| {
            log::warn!("discarding unreadable analytics state: {error}");
            AnalyticsDisk::default()
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => AnalyticsDisk::default(),
        Err(error) => {
            log::warn!("could not read analytics state: {error}");
            AnalyticsDisk::default()
        }
    };
    if !uuid_shape(&disk.install_id) {
        disk.install_id = installation_uuid();
    }
    disk.pending.retain(safe_pending_event);
    if disk
        .last_version
        .as_deref()
        .is_some_and(|version| version.len() > 80 || version.chars().any(char::is_control))
    {
        disk.last_version = None;
    }
    if disk.usage.app_open_seconds > 7 * 24 * 60 * 60
        || disk.usage.ui_active_seconds > 7 * 24 * 60 * 60
        || disk.usage.proxy_active_seconds > 7 * 24 * 60 * 60
        || disk
            .usage
            .started_at
            .as_deref()
            .is_some_and(|started_at| !timestamp_shape(started_at))
    {
        disk.usage = UsagePeriod::default();
    }
    if disk.pending.len() > MAX_PENDING_EVENTS {
        disk.pending
            .drain(..disk.pending.len() - MAX_PENDING_EVENTS);
    }
    disk
}

fn ensure_loaded(runtime: &mut RuntimeState) -> Result<PathBuf, String> {
    let path = analytics_path()?;
    if !runtime.loaded {
        runtime.disk = load_disk(&path);
        runtime.loaded = true;
    }
    Ok(path)
}

fn save_disk(path: &Path, disk: &AnalyticsDisk) -> Result<(), String> {
    projects::ensure_private_dir(path.parent().ok_or("invalid analytics path")?)?;
    let data = serde_json::to_vec_pretty(disk).map_err(|error| error.to_string())?;
    projects::write_private(path, &data)
}

fn remove_disk(path: &Path) -> Result<(), String> {
    match fs::remove_file(path) {
        Ok(()) => Ok(()),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => Ok(()),
        Err(error) => Err(error.to_string()),
    }
}

fn common_properties() -> serde_json::Map<String, Value> {
    let mut properties = serde_json::Map::new();
    properties.insert("$geoip_disable".into(), Value::Bool(true));
    properties.insert(
        "app_version".into(),
        Value::String(release_version().into()),
    );
    properties.insert(
        "release_channel".into(),
        Value::String(release_channel().into()),
    );
    properties.insert("os".into(), Value::String(std::env::consts::OS.into()));
    properties
}

fn event(name: &str, extra: impl IntoIterator<Item = (String, Value)>) -> AnalyticsEvent {
    let mut properties = common_properties();
    properties.extend(extra);
    AnalyticsEvent {
        event: name.to_string(),
        uuid: event_uuid(),
        timestamp: timestamp(),
        properties,
    }
}

fn push_event(disk: &mut AnalyticsDisk, item: AnalyticsEvent) {
    if disk.pending.len() == MAX_PENDING_EVENTS {
        disk.pending.remove(0);
    }
    disk.pending.push(item);
}

fn finalize_usage(disk: &mut AnalyticsDisk) {
    let usage = std::mem::take(&mut disk.usage);
    if usage.app_open_seconds == 0
        && usage.ui_active_seconds == 0
        && usage.proxy_active_seconds == 0
    {
        return;
    }
    let mut item = event(
        "usage_period",
        [
            ("app_open_seconds".into(), usage.app_open_seconds.into()),
            ("ui_active_seconds".into(), usage.ui_active_seconds.into()),
            (
                "proxy_active_seconds".into(),
                usage.proxy_active_seconds.into(),
            ),
        ],
    );
    if let Some(started_at) = usage.started_at {
        item.properties
            .insert("period_started_at".into(), Value::String(started_at));
    }
    push_event(disk, item);
}

fn clear_pending(runtime: &mut RuntimeState, path: &Path) -> Result<(), String> {
    runtime.disk.pending.clear();
    runtime.disk.usage = UsagePeriod::default();
    save_disk(path, &runtime.disk)
}

fn policy_allows_collection(state: &AnalyticsState) -> Result<bool, String> {
    match require_product_egress() {
        Ok(()) => Ok(true),
        Err(_) => {
            state.cancel_requests();
            let mut runtime = state.inner.lock().expect("analytics lock");
            let path = ensure_loaded(&mut runtime)?;
            clear_pending(&mut runtime, &path)?;
            Ok(false)
        }
    }
}

fn status() -> Result<AnalyticsStatus, String> {
    let settings = read_desktop_settings()?;
    let enabled = settings.analytics_enabled;
    Ok(AnalyticsStatus {
        available: available(),
        enabled,
        // Builds released before the first-run question already allowed an
        // explicit Settings opt-in. Never ask those users a second time.
        prompted: settings.analytics_prompted || enabled,
        suspended: enabled && available() && require_product_egress().is_err(),
        region: "EU",
    })
}

#[tauri::command]
pub fn get_analytics_status() -> Result<AnalyticsStatus, String> {
    status()
}

#[tauri::command]
pub fn set_analytics_enabled(
    enabled: bool,
    state: State<'_, AnalyticsState>,
) -> Result<AnalyticsStatus, String> {
    if enabled && !available() {
        return Err("anonymous analytics are unavailable in this build".into());
    }
    let mut settings = read_desktop_settings().unwrap_or_default();
    let preference_changed = settings.analytics_enabled != enabled;
    settings.analytics_prompted = true;
    if !preference_changed {
        save_desktop_settings(&settings)?;
        return status();
    }
    let path = analytics_path()?;
    if !enabled {
        state.cancel_requests();
    }
    let mut runtime = state.inner.lock().expect("analytics lock");
    if enabled {
        runtime.disk = load_disk(&path);
        runtime.loaded = true;
        runtime.session_started = false;
        save_disk(&path, &runtime.disk)?;
        settings.analytics_enabled = true;
        save_desktop_settings(&settings)?;
    } else {
        settings.analytics_enabled = false;
        save_desktop_settings(&settings)?;
        // Catch a new flush that began between the first cancellation and
        // committing the disabled preference.
        state.cancel_requests();
        runtime.disk = AnalyticsDisk::default();
        runtime.loaded = false;
        runtime.session_started = false;
        remove_disk(&path)?;
    }
    drop(runtime);
    status()
}

#[tauri::command]
pub async fn start_analytics(state: State<'_, AnalyticsState>) -> Result<AnalyticsStatus, String> {
    if !available() || !read_desktop_settings()?.analytics_enabled {
        return status();
    }
    let generation = state.generation.load(Ordering::Acquire);
    if !policy_allows_collection(&state)? {
        return status();
    }
    {
        let mut runtime = state.inner.lock().expect("analytics lock");
        if state.generation.load(Ordering::Acquire) != generation
            || !read_desktop_settings()?.analytics_enabled
        {
            return status();
        }
        if runtime.session_started {
            return status();
        }
        let path = ensure_loaded(&mut runtime)?;
        runtime.session_started = true;
        push_event(&mut runtime.disk, event("app_opened", []));
        if let Some(previous) = runtime.disk.last_version.clone() {
            if previous != release_version() {
                push_event(
                    &mut runtime.disk,
                    event(
                        "app_updated",
                        [
                            ("from_version".into(), Value::String(previous)),
                            (
                                "to_version".into(),
                                Value::String(release_version().to_string()),
                            ),
                        ],
                    ),
                );
            }
        }
        runtime.disk.last_version = Some(release_version().to_string());
        save_disk(&path, &runtime.disk)?;
    }
    let _ = flush(&state).await;
    status()
}

#[tauri::command]
pub fn record_analytics_usage(
    app_open_seconds: u64,
    ui_active_seconds: u64,
    proxy_active_seconds: u64,
    state: State<'_, AnalyticsState>,
) -> Result<(), String> {
    if !available() || !read_desktop_settings()?.analytics_enabled {
        return Ok(());
    }
    if [app_open_seconds, ui_active_seconds, proxy_active_seconds]
        .into_iter()
        .any(|seconds| seconds > MAX_REPORTED_SECONDS)
    {
        return Err("analytics duration is outside the accepted range".into());
    }
    let generation = state.generation.load(Ordering::Acquire);
    if !policy_allows_collection(&state)? {
        return Ok(());
    }
    let mut runtime = state.inner.lock().expect("analytics lock");
    if state.generation.load(Ordering::Acquire) != generation
        || !read_desktop_settings()?.analytics_enabled
    {
        return Ok(());
    }
    let path = ensure_loaded(&mut runtime)?;
    if runtime.disk.usage.started_at.is_none() {
        runtime.disk.usage.started_at = Some(timestamp());
    }
    runtime.disk.usage.app_open_seconds = runtime
        .disk
        .usage
        .app_open_seconds
        .saturating_add(app_open_seconds);
    runtime.disk.usage.ui_active_seconds = runtime
        .disk
        .usage
        .ui_active_seconds
        .saturating_add(ui_active_seconds);
    runtime.disk.usage.proxy_active_seconds = runtime
        .disk
        .usage
        .proxy_active_seconds
        .saturating_add(proxy_active_seconds);
    save_disk(&path, &runtime.disk)
}

#[tauri::command]
pub fn record_analytics_feature(
    feature: String,
    state: State<'_, AnalyticsState>,
) -> Result<(), String> {
    if !FEATURES.contains(&feature.as_str()) {
        return Err("unknown analytics feature".into());
    }
    if !available() || !read_desktop_settings()?.analytics_enabled {
        return Ok(());
    }
    let generation = state.generation.load(Ordering::Acquire);
    if !policy_allows_collection(&state)? {
        return Ok(());
    }
    let mut runtime = state.inner.lock().expect("analytics lock");
    if state.generation.load(Ordering::Acquire) != generation
        || !read_desktop_settings()?.analytics_enabled
    {
        return Ok(());
    }
    let path = ensure_loaded(&mut runtime)?;
    push_event(
        &mut runtime.disk,
        event("feature_used", [("feature".into(), Value::String(feature))]),
    );
    save_disk(&path, &runtime.disk)
}

fn capture_body(install_id: &str, created_at: &str, events: &[AnalyticsEvent]) -> Value {
    json!({
        "created_at": created_at,
        "batch": events.iter().map(|item| json!({
            "event": item.event,
            "uuid": item.uuid,
            "distinct_id": install_id,
            "timestamp": item.timestamp,
            "options": { "process_person_profile": false },
            "properties": item.properties,
        })).collect::<Vec<_>>()
    })
}

fn capture_outcome(
    events: &[AnalyticsEvent],
    payload: CaptureResponse,
) -> Result<SendOutcome, String> {
    let mut completed = HashSet::new();
    let mut retry_later = false;
    for item in events {
        let result = payload
            .results
            .get(&item.uuid)
            .ok_or_else(|| format!("PostHog omitted capture result for event {}", item.uuid))?;
        if result.result == "retry" {
            retry_later = true;
        } else {
            // ok and warning were stored; drop is intentionally final.
            // Capture v1 defines unknown future result values as stored.
            completed.insert(item.uuid.clone());
        }
    }
    Ok(SendOutcome {
        completed,
        retry_later,
    })
}

async fn send_batch(
    token: &'static str,
    install_id: &str,
    events: &[AnalyticsEvent],
) -> Result<SendOutcome, String> {
    if rustls::crypto::CryptoProvider::get_default().is_none() {
        let _ = rustls::crypto::ring::default_provider().install_default();
    }
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(10))
        .build()
        .map_err(|error| error.to_string())?;
    let request_timestamp = timestamp();
    let request_id = installation_uuid();
    let sdk_info = format!("lanius/{}", release_version());
    let response = client
        .post(POSTHOG_ENDPOINT)
        .bearer_auth(token)
        .header("User-Agent", &sdk_info)
        .header("PostHog-Sdk-Info", &sdk_info)
        .header("PostHog-Request-Id", request_id)
        .header("PostHog-Attempt", "1")
        .header("PostHog-Request-Timestamp", &request_timestamp)
        .json(&capture_body(install_id, &request_timestamp, events))
        .send()
        .await
        .map_err(|error| error.to_string())?;
    let status = response.status();
    if status == reqwest::StatusCode::OK {
        let data = response
            .bytes()
            .await
            .map_err(|error| format!("PostHog returned an invalid capture response: {error}"))?;
        if data.len() > 64 * 1024 {
            return Err("PostHog returned an oversized capture response".into());
        }
        let payload = serde_json::from_slice::<CaptureResponse>(&data)
            .map_err(|error| format!("PostHog returned an invalid capture response: {error}"))?;
        return capture_outcome(events, payload);
    }
    if matches!(
        status,
        reqwest::StatusCode::NOT_FOUND
            | reqwest::StatusCode::REQUEST_TIMEOUT
            | reqwest::StatusCode::TOO_MANY_REQUESTS
            | reqwest::StatusCode::INTERNAL_SERVER_ERROR
            | reqwest::StatusCode::BAD_GATEWAY
            | reqwest::StatusCode::SERVICE_UNAVAILABLE
            | reqwest::StatusCode::GATEWAY_TIMEOUT
    ) {
        return Err(format!("PostHog temporarily refused analytics: {status}"));
    }
    log::warn!("PostHog permanently refused an analytics batch: {status}");
    Ok(SendOutcome {
        completed: events.iter().map(|item| item.uuid.clone()).collect(),
        retry_later: false,
    })
}

async fn flush(state: &AnalyticsState) -> Result<(), String> {
    let generation = state.generation.load(Ordering::Acquire);
    if !available() || !read_desktop_settings()?.analytics_enabled {
        return Ok(());
    }
    if !policy_allows_collection(state)? {
        return Ok(());
    }
    if state
        .sending
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        return Ok(());
    }
    let _sending = SendingGuard(&state.sending);

    {
        let mut runtime = state.inner.lock().expect("analytics lock");
        if state.generation.load(Ordering::Acquire) != generation
            || !read_desktop_settings()?.analytics_enabled
        {
            return Ok(());
        }
        let path = ensure_loaded(&mut runtime)?;
        finalize_usage(&mut runtime.disk);
        save_disk(&path, &runtime.disk)?;
    }

    loop {
        let (install_id, batch) = {
            let mut runtime = state.inner.lock().expect("analytics lock");
            if state.generation.load(Ordering::Acquire) != generation
                || !read_desktop_settings()?.analytics_enabled
            {
                return Ok(());
            }
            ensure_loaded(&mut runtime)?;
            (
                runtime.disk.install_id.clone(),
                runtime
                    .disk
                    .pending
                    .iter()
                    .take(MAX_BATCH_EVENTS)
                    .cloned()
                    .collect::<Vec<_>>(),
            )
        };
        if batch.is_empty() {
            return Ok(());
        }
        let token = project_token().ok_or("anonymous analytics are unavailable")?;
        let result = tokio::select! {
            biased;
            _ = state.cancelled(generation) => Err(SEND_CANCELLED.to_string()),
            result = monitored_product_egress(send_batch(token, &install_id, &batch)) => result,
        };
        let outcome = match result {
            Ok(outcome) => outcome,
            Err(error) if error == SEND_CANCELLED => return Ok(()),
            Err(error) if error.contains(LOCKDOWN_BLOCKED) || error.contains(UNCONFIRMED) => {
                let mut runtime = state.inner.lock().expect("analytics lock");
                if !read_desktop_settings()?.analytics_enabled {
                    return Ok(());
                }
                let path = ensure_loaded(&mut runtime)?;
                clear_pending(&mut runtime, &path)?;
                return Ok(());
            }
            Err(error) => return Err(error),
        };
        if state.generation.load(Ordering::Acquire) != generation {
            return Ok(());
        }
        let retry_later = outcome.retry_later;
        let mut runtime = state.inner.lock().expect("analytics lock");
        if state.generation.load(Ordering::Acquire) != generation
            || !read_desktop_settings()?.analytics_enabled
        {
            return Ok(());
        }
        let path = ensure_loaded(&mut runtime)?;
        runtime
            .disk
            .pending
            .retain(|item| !outcome.completed.contains(&item.uuid));
        save_disk(&path, &runtime.disk)?;
        if retry_later {
            return Err("PostHog asked to retry part of the analytics batch later".into());
        }
    }
}

#[tauri::command]
pub async fn flush_analytics(state: State<'_, AnalyticsState>) -> Result<(), String> {
    flush(&state).await
}

/// Lockdown transitions call this synchronously before restarting the engine.
/// A period recorded on a sensitive network must never be sent later.
pub fn discard_pending(state: &AnalyticsState) {
    state.cancel_requests();
    let result = (|| {
        if !read_desktop_settings()?.analytics_enabled {
            return Ok(());
        }
        let mut runtime = state.inner.lock().expect("analytics lock");
        let path = ensure_loaded(&mut runtime)?;
        clear_pending(&mut runtime, &path)
    })();
    if let Err(error) = result {
        log::warn!("could not discard analytics during Lockdown transition: {error}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capture_payload_is_personless_and_has_no_traffic_fields() {
        let item = event(
            "usage_period",
            [
                ("app_open_seconds".into(), Value::from(30)),
                ("ui_active_seconds".into(), Value::from(20)),
                ("proxy_active_seconds".into(), Value::from(10)),
            ],
        );
        let body = capture_body("installation", "2026-12-07T00:00:00.000Z", &[item]);
        assert_eq!(body["created_at"], "2026-12-07T00:00:00.000Z");
        let event = &body["batch"][0];
        assert_eq!(event["options"]["process_person_profile"], false);
        assert_eq!(event["properties"]["$geoip_disable"], true);
        let encoded = serde_json::to_string(&body).unwrap();
        for forbidden in ["url", "host", "header", "body", "project", "ip_address"] {
            assert!(
                !encoded.contains(forbidden),
                "unexpected field: {forbidden}"
            );
        }
    }

    #[test]
    fn usage_is_emitted_as_one_bounded_period() {
        let mut disk = AnalyticsDisk {
            usage: UsagePeriod {
                started_at: Some("2026-12-07T00:00:00.000Z".into()),
                app_open_seconds: 900,
                ui_active_seconds: 480,
                proxy_active_seconds: 300,
            },
            ..AnalyticsDisk::default()
        };
        finalize_usage(&mut disk);
        assert_eq!(disk.pending.len(), 1);
        assert_eq!(disk.pending[0].event, "usage_period");
        assert_eq!(disk.pending[0].properties["ui_active_seconds"], 480);
        assert_eq!(disk.usage.app_open_seconds, 0);
    }

    #[test]
    fn queue_drops_the_oldest_event_at_its_privacy_bound() {
        let mut disk = AnalyticsDisk::default();
        for index in 0..=MAX_PENDING_EVENTS {
            push_event(
                &mut disk,
                event("feature_used", [("feature".into(), Value::from(index))]),
            );
        }
        assert_eq!(disk.pending.len(), MAX_PENDING_EVENTS);
        assert_eq!(disk.pending[0].properties["feature"], 1);
    }

    #[test]
    fn identifiers_use_separate_uuid_kinds() {
        let install = installation_uuid();
        let event = event_uuid();
        assert_eq!(install.as_bytes()[14], b'4');
        assert_eq!(event.as_bytes()[14], b'7');
        assert_eq!(install.len(), 36);
        assert_eq!(event.len(), 36);
    }

    #[test]
    fn lockdown_discard_clears_both_queued_and_partial_usage() {
        let directory = tempfile::tempdir().unwrap();
        let path = directory.path().join("analytics.json");
        let mut runtime = RuntimeState {
            loaded: true,
            disk: AnalyticsDisk {
                install_id: installation_uuid(),
                pending: vec![event("app_opened", [])],
                usage: UsagePeriod {
                    app_open_seconds: 20,
                    ..UsagePeriod::default()
                },
                ..AnalyticsDisk::default()
            },
            session_started: true,
        };
        clear_pending(&mut runtime, &path).unwrap();
        assert!(runtime.disk.pending.is_empty());
        assert_eq!(runtime.disk.usage.app_open_seconds, 0);
        let saved: AnalyticsDisk = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        assert!(saved.pending.is_empty());
        assert_eq!(saved.usage.app_open_seconds, 0);
    }

    #[test]
    fn persisted_events_cannot_add_unapproved_properties() {
        let mut item = event("app_opened", []);
        assert!(safe_pending_event(&item));
        item.properties.insert(
            "captured_url".into(),
            Value::String("https://private/".into()),
        );
        assert!(!safe_pending_event(&item));
    }

    #[test]
    fn capture_v1_keeps_only_events_that_posthog_asks_to_retry() {
        let stored = event("app_opened", []);
        let retry = event("feature_used", [("feature".into(), Value::from("proxy"))]);
        let payload = CaptureResponse {
            results: HashMap::from([
                (
                    stored.uuid.clone(),
                    CaptureResult {
                        result: "ok".into(),
                    },
                ),
                (
                    retry.uuid.clone(),
                    CaptureResult {
                        result: "retry".into(),
                    },
                ),
            ]),
        };
        let outcome = capture_outcome(&[stored.clone(), retry.clone()], payload).unwrap();
        assert!(outcome.completed.contains(&stored.uuid));
        assert!(!outcome.completed.contains(&retry.uuid));
        assert!(outcome.retry_later);
    }

    #[tokio::test]
    async fn opt_out_signal_cancels_the_active_generation() {
        let state = AnalyticsState::default();
        let generation = state.generation.load(Ordering::Acquire);
        state.cancel_requests();
        tokio::time::timeout(Duration::from_millis(10), state.cancelled(generation))
            .await
            .expect("cancellation should already be observable");
    }
}
