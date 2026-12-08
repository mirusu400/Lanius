//! Snapshot the Lanius webview, either onto the macOS clipboard or as PNG
//! bytes for a plugin that declared the `ui.capture` permission.

use std::sync::mpsc::Receiver;

#[tauri::command]
pub async fn capture_current_window(window: tauri::WebviewWindow) -> Result<(), String> {
    log::info!("window capture requested");
    #[cfg(target_os = "macos")]
    {
        use objc2_app_kit::{NSPasteboard, NSPasteboardTypeTIFF};

        snapshot(window, |image| {
            let data = image
                .TIFFRepresentation()
                .ok_or_else(|| "could not encode the screenshot".to_string())?;
            let pasteboard = NSPasteboard::generalPasteboard();
            pasteboard.clearContents();
            if !pasteboard.setData_forType(Some(&data), unsafe { NSPasteboardTypeTIFF }) {
                return Err("could not copy the screenshot to the clipboard".to_string());
            }
            Ok(())
        })
        .await
    }

    #[cfg(not(target_os = "macos"))]
    {
        let _ = window;
        Err("window capture is currently available on macOS only".to_string())
    }
}

/// Return the webview snapshot as PNG bytes (an ArrayBuffer in JavaScript).
#[tauri::command]
pub async fn capture_current_window_png(
    window: tauri::WebviewWindow,
) -> Result<tauri::ipc::Response, String> {
    log::info!("window PNG capture requested");
    capture_png(window).await.map(tauri::ipc::Response::new)
}

/// Wait off the async runtime for a snapshot completed on the UI thread.
async fn receive<T: Send + 'static>(receiver: Receiver<Result<T, String>>) -> Result<T, String> {
    use std::time::Duration;

    tauri::async_runtime::spawn_blocking(move || receiver.recv_timeout(Duration::from_secs(10)))
        .await
        .map_err(|err| err.to_string())?
        .map_err(|err| err.to_string())?
}

/// Capture the webview as PNG bytes.
pub(crate) async fn capture_png(window: tauri::WebviewWindow) -> Result<Vec<u8>, String> {
    // WebView2 and WebKitGTK have nothing to render while the window is
    // minimised and fail or return a blank image, so say why instead.
    #[cfg(any(target_os = "windows", target_os = "linux"))]
    if window.is_minimized().unwrap_or(false) {
        return Err("the Lanius window is minimized; restore it to capture".to_string());
    }
    platform_png(window).await
}

#[cfg(target_os = "macos")]
async fn platform_png(window: tauri::WebviewWindow) -> Result<Vec<u8>, String> {
    use objc2_app_kit::{NSBitmapImageFileType, NSBitmapImageRep};
    use objc2_foundation::NSDictionary;

    snapshot(window, |image| {
        let tiff = image
            .TIFFRepresentation()
            .ok_or_else(|| "could not encode the screenshot".to_string())?;
        let bitmap = NSBitmapImageRep::imageRepWithData(&tiff)
            .ok_or_else(|| "could not read the screenshot bitmap".to_string())?;
        let png = unsafe {
            bitmap.representationUsingType_properties(
                NSBitmapImageFileType::PNG,
                &NSDictionary::new(),
            )
        }
        .ok_or_else(|| "could not encode the screenshot as PNG".to_string())?;
        Ok(png.to_vec())
    })
    .await
}

/// WebView2 writes the PNG into a memory stream on the UI thread.
#[cfg(target_os = "windows")]
async fn platform_png(window: tauri::WebviewWindow) -> Result<Vec<u8>, String> {
    use std::sync::mpsc::sync_channel;
    use webview2_com::CapturePreviewCompletedHandler;
    use webview2_com::Microsoft::Web::WebView2::Win32::COREWEBVIEW2_CAPTURE_PREVIEW_IMAGE_FORMAT_PNG;
    use windows::Win32::System::Com::IStream;
    use windows::Win32::UI::Shell::{IStream_Read, IStream_Reset, IStream_Size, SHCreateMemStream};

    fn read_stream(stream: &IStream) -> Result<Vec<u8>, String> {
        unsafe {
            let size = IStream_Size(stream).map_err(|err| err.to_string())?;
            let size =
                u32::try_from(size).map_err(|_| "the screenshot is too large".to_string())?;
            IStream_Reset(stream).map_err(|err| err.to_string())?;
            let mut png = vec![0u8; size as usize];
            IStream_Read(stream, png.as_mut_ptr().cast(), size).map_err(|err| err.to_string())?;
            Ok(png)
        }
    }

    let (sender, receiver) = sync_channel(1);
    window
        .with_webview(move |webview| {
            let completed = sender.clone();
            let started = (|| -> Result<(), String> {
                let core = unsafe { webview.controller().CoreWebView2() }
                    .map_err(|err| format!("webview is unavailable: {err}"))?;
                let stream = unsafe { SHCreateMemStream(None) }
                    .ok_or_else(|| "could not allocate the screenshot buffer".to_string())?;
                let output = stream.clone();
                let handler = CapturePreviewCompletedHandler::create(Box::new(move |result| {
                    log::info!("webview snapshot completed");
                    let png = result
                        .map_err(|err| format!("webview snapshot failed: {err}"))
                        .and_then(|()| read_stream(&output));
                    let _ = completed.send(png);
                    Ok(())
                }));
                unsafe {
                    core.CapturePreview(
                        COREWEBVIEW2_CAPTURE_PREVIEW_IMAGE_FORMAT_PNG,
                        &stream,
                        &handler,
                    )
                }
                .map_err(|err| format!("webview snapshot failed: {err}"))
            })();
            if let Err(err) = started {
                let _ = sender.send(Err(err));
            }
        })
        .map_err(|err| err.to_string())?;
    receive(receiver).await
}

/// WebKitGTK renders the visible area to a cairo surface on the UI thread.
#[cfg(target_os = "linux")]
async fn platform_png(window: tauri::WebviewWindow) -> Result<Vec<u8>, String> {
    use std::sync::mpsc::sync_channel;
    use webkit2gtk::{SnapshotOptions, SnapshotRegion, WebViewExt};

    let (sender, receiver) = sync_channel(1);
    window
        .with_webview(move |webview| {
            webview.inner().snapshot(
                SnapshotRegion::Visible,
                SnapshotOptions::NONE,
                None::<&webkit2gtk::gio::Cancellable>,
                move |result| {
                    log::info!("webview snapshot completed");
                    let png = result
                        .map_err(|err| format!("webview snapshot failed: {err}"))
                        .and_then(|surface| {
                            let mut png = Vec::new();
                            surface.write_to_png(&mut png).map_err(|err| {
                                format!("could not encode the screenshot as PNG: {err}")
                            })?;
                            Ok(png)
                        });
                    let _ = sender.send(png);
                },
            );
        })
        .map_err(|err| err.to_string())?;
    receive(receiver).await
}

#[cfg(not(any(target_os = "macos", target_os = "windows", target_os = "linux")))]
async fn platform_png(window: tauri::WebviewWindow) -> Result<Vec<u8>, String> {
    let _ = window;
    Err("window capture is not available on this platform".to_string())
}

/// Take a WKWebView snapshot and convert it on the UI thread, where AppKit
/// objects must stay; only the converted, `Send` result crosses threads.
#[cfg(target_os = "macos")]
async fn snapshot<T, F>(window: tauri::WebviewWindow, convert: F) -> Result<T, String>
where
    T: Send + 'static,
    F: FnOnce(&objc2_app_kit::NSImage) -> Result<T, String> + Send + 'static,
{
    use block2::RcBlock;
    use objc2_app_kit::NSImage;
    use objc2_foundation::NSError;
    use objc2_web_kit::WKWebView;
    use std::cell::Cell;
    use std::sync::mpsc::sync_channel;

    let (sender, receiver) = sync_channel(1);
    window
        .with_webview(move |webview| {
            // WKWebView and AppKit must be accessed on the UI thread.
            let native = unsafe { &*webview.inner().cast::<WKWebView>() };
            let convert = Cell::new(Some(convert));
            let completion = RcBlock::new(move |image: *mut NSImage, error: *mut NSError| {
                log::info!("webview snapshot completed");
                let result = (|| {
                    if !error.is_null() {
                        return Err(format!("webview snapshot failed: {}", unsafe { &*error }));
                    }
                    let image = unsafe { image.as_ref() }
                        .ok_or_else(|| "webview snapshot returned no image".to_string())?;
                    let convert = convert
                        .take()
                        .ok_or_else(|| "webview snapshot completed twice".to_string())?;
                    convert(image)
                })();
                let _ = sender.send(result);
            });
            unsafe {
                native.takeSnapshotWithConfiguration_completionHandler(None, &completion);
            }
        })
        .map_err(|err| err.to_string())?;
    receive(receiver).await
}
