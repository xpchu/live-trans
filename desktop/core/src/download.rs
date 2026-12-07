//! Downloads large model files: resumable, with progress, and never leaving half a file under the
//! final name.

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use futures_util::StreamExt;
use tokio::io::AsyncWriteExt;

use crate::i18n::tr;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DownloadError {
    Cancelled,
    Failed(String),
}

impl std::fmt::Display for DownloadError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            DownloadError::Cancelled => f.write_str(tr("下载已取消")),
            DownloadError::Failed(message) => f.write_str(&tr("下载失败：{error}").replace("{error}", message)),
        }
    }
}

impl std::error::Error for DownloadError {}

fn failed(error: impl std::fmt::Display) -> DownloadError {
    DownloadError::Failed(error.to_string())
}

/// Downloads `url` to `destination`, continuing a `.part` file left by an earlier attempt.
/// `progress` receives the bytes so far and the total, when known.
pub async fn download(
    client: &reqwest::Client,
    url: &str,
    destination: &Path,
    expected_size: Option<u64>,
    cancel: &AtomicBool,
    mut progress: impl FnMut(u64, Option<u64>),
) -> Result<(), DownloadError> {
    if let Some(folder) = destination.parent() {
        tokio::fs::create_dir_all(folder).await.map_err(failed)?;
    }
    let mut part = destination.as_os_str().to_owned();
    part.push(".part");
    let part = std::path::PathBuf::from(part);
    let mut have = tokio::fs::metadata(&part).await.map(|m| m.len()).unwrap_or(0);
    if expected_size.is_some_and(|size| have > size) {
        have = 0;
    }

    let mut request = client.get(url).timeout(Duration::from_secs(24 * 3600));
    if have > 0 {
        request = request.header(reqwest::header::RANGE, format!("bytes={have}-"));
    }
    let response = request.send().await.map_err(failed)?;
    let status = response.status();
    if !status.is_success() {
        return Err(DownloadError::Failed(format!("HTTP {status}")));
    }
    // A server that ignores the range sends the whole file again.
    let resumed = status == reqwest::StatusCode::PARTIAL_CONTENT;
    if !resumed {
        have = 0;
    }
    let total = response.content_length().map(|length| length + have).or(expected_size);
    let mut file =
        tokio::fs::OpenOptions::new().create(true).write(true).append(resumed).truncate(!resumed).open(&part).await.map_err(failed)?;
    progress(have, total);
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        if cancel.load(Ordering::Relaxed) {
            file.flush().await.map_err(failed)?;
            return Err(DownloadError::Cancelled);
        }
        let chunk = chunk.map_err(failed)?;
        file.write_all(&chunk).await.map_err(failed)?;
        have += chunk.len() as u64;
        progress(have, total);
    }
    file.flush().await.map_err(failed)?;
    drop(file);
    if let Some(size) = total.filter(|&size| size != have) {
        return Err(DownloadError::Failed(format!("{have} / {size} bytes")));
    }
    tokio::fs::rename(&part, destination).await.map_err(failed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::AsyncReadExt;
    use tokio::net::TcpListener;

    /// Serves `body`, honouring a Range header, once per connection.
    async fn server(body: Vec<u8>) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        tokio::spawn(async move {
            loop {
                let Ok((mut socket, _)) = listener.accept().await else { return };
                let body = body.clone();
                tokio::spawn(async move {
                    let mut request = Vec::new();
                    let mut buffer = [0u8; 1024];
                    while !request.windows(4).any(|w| w == b"\r\n\r\n") {
                        let n = socket.read(&mut buffer).await.unwrap();
                        if n == 0 {
                            return;
                        }
                        request.extend_from_slice(&buffer[..n]);
                    }
                    let text = String::from_utf8_lossy(&request).to_lowercase();
                    let start = text
                        .lines()
                        .find_map(|line| line.strip_prefix("range: bytes="))
                        .and_then(|range| range.trim_end_matches('-').trim_end_matches("-\r").parse::<usize>().ok());
                    let (status, part) = match start {
                        Some(start) => ("206 Partial Content", &body[start..]),
                        None => ("200 OK", &body[..]),
                    };
                    let head = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", part.len());
                    socket.write_all(head.as_bytes()).await.unwrap();
                    socket.write_all(part).await.unwrap();
                });
            }
        });
        format!("http://{address}/file.gguf")
    }

    #[tokio::test]
    async fn downloads_and_resumes() {
        let body: Vec<u8> = (0..100_000u32).map(|i| (i % 251) as u8).collect();
        let url = server(body.clone()).await;
        let folder = std::env::temp_dir().join(format!("livetrans-download-{}", uuid::Uuid::new_v4()));
        let destination = folder.join("model.gguf");
        let client = reqwest::Client::new();
        let never = AtomicBool::new(false);

        // Half of it from an earlier attempt.
        tokio::fs::create_dir_all(&folder).await.unwrap();
        tokio::fs::write(folder.join("model.gguf.part"), &body[..40_000]).await.unwrap();
        let mut seen = Vec::new();
        download(&client, &url, &destination, Some(body.len() as u64), &never, |have, total| seen.push((have, total))).await.unwrap();
        assert_eq!(tokio::fs::read(&destination).await.unwrap(), body);
        assert_eq!(seen[0], (40_000, Some(100_000)));
        assert_eq!(*seen.last().unwrap(), (100_000, Some(100_000)));
        assert!(!folder.join("model.gguf.part").exists());

        let cancelled = AtomicBool::new(true);
        let other = folder.join("other.gguf");
        assert_eq!(download(&client, &url, &other, None, &cancelled, |_, _| {}).await, Err(DownloadError::Cancelled));
        assert!(!other.exists());

        let missing = download(&client, "http://127.0.0.1:9/nothing", &other, None, &never, |_, _| {}).await;
        assert!(matches!(missing, Err(DownloadError::Failed(_))));
        tokio::fs::remove_dir_all(folder).await.unwrap();
    }
}
