//! Snapshot the Lanius webview, either onto the macOS clipboard or as PNG
//! bytes for a plugin that declared the `ui.capture` permission.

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
    #[cfg(target_os = "macos")]
    {
        use objc2_app_kit::{NSBitmapImageFileType, NSBitmapImageRep};
        use objc2_foundation::NSDictionary;

        let png = snapshot(window, |image| {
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
        .await?;
        Ok(tauri::ipc::Response::new(png))
    }

    #[cfg(not(target_os = "macos"))]
    {
        let _ = window;
        Err("window capture is currently available on macOS only".to_string())
    }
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
    use std::time::Duration;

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

    tauri::async_runtime::spawn_blocking(move || receiver.recv_timeout(Duration::from_secs(10)))
        .await
        .map_err(|err| err.to_string())?
        .map_err(|err| err.to_string())?
}
