//! Open a solid red page, capture it through the same path as the MCP
//! `ui.capture` tool and check that the PNG really shows the page. CI runs
//! this on every desktop OS because each one uses a different webview API.
//!
//! cargo run --example capture_smoke [-- out.png]

use std::time::Duration;
use tauri::webview::PageLoadEvent;
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

const PAGE: &str = "<html><body style='margin:0;background:#ff0000'></body></html>";

/// Where the `smoke` scheme is reachable; WebView2 maps custom schemes onto
/// http://<scheme>.localhost.
#[cfg(windows)]
const PAGE_URL: &str = "http://smoke.localhost/";
#[cfg(not(windows))]
const PAGE_URL: &str = "smoke://localhost/";

fn main() {
    let output = std::env::args().nth(1);
    let mut context = tauri::generate_context!();
    context.config_mut().app.windows.clear();

    tauri::Builder::default()
        .register_uri_scheme_protocol("smoke", |_, _| {
            tauri::http::Response::builder()
                .header("Content-Type", "text/html")
                .body(PAGE.as_bytes().to_vec())
                .expect("valid response")
        })
        .setup(|app| {
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(Duration::from_secs(60)).await;
                eprintln!("capture smoke test timed out");
                handle.exit(2);
            });
            let url = WebviewUrl::CustomProtocol(PAGE_URL.parse().expect("valid page URL"));
            WebviewWindowBuilder::new(app, "capture", url)
                .title("Lanius capture smoke test")
                .inner_size(480.0, 320.0)
                .on_page_load(move |webview, payload| {
                    if payload.event() != PageLoadEvent::Finished {
                        return;
                    }
                    let window = webview.clone();
                    let output = output.clone();
                    tauri::async_runtime::spawn(async move {
                        // Loading finishes before the first paint.
                        tokio::time::sleep(Duration::from_secs(1)).await;
                        let handle = window.app_handle().clone();
                        let code = match check(window, output.as_deref()).await {
                            Ok(summary) => {
                                println!("capture smoke test passed: {summary}");
                                0
                            }
                            Err(err) => {
                                eprintln!("capture smoke test failed: {err}");
                                1
                            }
                        };
                        handle.exit(code);
                    });
                })
                .build()?;
            Ok(())
        })
        .run(context)
        .expect("failed to run the capture smoke test");
}

async fn check(window: tauri::WebviewWindow, output: Option<&str>) -> Result<String, String> {
    let png = lanius_lib::capture_window_png(window).await?;
    if let Some(path) = output {
        std::fs::write(path, &png).map_err(|err| format!("could not write {path}: {err}"))?;
    }

    let mut decoder = png::Decoder::new(png.as_slice());
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = decoder
        .read_info()
        .map_err(|err| format!("not a PNG: {err}"))?;
    let mut pixels = vec![0; reader.output_buffer_size()];
    let frame = reader
        .next_frame(&mut pixels)
        .map_err(|err| format!("unreadable PNG: {err}"))?;
    let channels = frame.color_type.samples();
    if channels < 3 {
        return Err(format!("unexpected colour type {:?}", frame.color_type));
    }

    let total = (frame.width * frame.height) as usize;
    if total == 0 {
        return Err("the PNG is empty".to_string());
    }
    let red = pixels[..frame.buffer_size()]
        .chunks_exact(channels)
        .filter(|pixel| pixel[0] > 200 && pixel[1] < 60 && pixel[2] < 60)
        .count();
    let share = red * 100 / total;
    let summary = format!(
        "{}x{} {:?}, {} bytes, {share}% red",
        frame.width,
        frame.height,
        frame.color_type,
        png.len()
    );
    if share < 90 {
        return Err(format!("the capture does not show the page ({summary})"));
    }
    Ok(summary)
}
