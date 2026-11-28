mod backend;
mod env;
use std::path::{Path, PathBuf};
use tauri::Manager;
#[tauri::command]
fn greet(name: &str) -> String {
    format!("Hello, {}! You've been greeted from Rust!", name)
}

#[tauri::command]
fn default_output_directory(window: tauri::Window) -> Result<String, String> {
    if window.label() != "main" {
        return Err("仅主窗口可获取默认输出目录".into());
    }
    #[cfg(debug_assertions)]
    let project = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .ok_or("无法解析项目输出目录")?;
    #[cfg(debug_assertions)]
    let output = project.join("outputs");
    #[cfg(not(debug_assertions))]
    let output = window.app_handle().path().app_local_data_dir().map_err(|e| e.to_string())?.join("outputs");
    std::fs::create_dir_all(&output).map_err(|error| format!("默认输出目录创建失败：{error}"))?;
    Ok(output.to_string_lossy().replace('\\', "/"))
}

#[cfg(windows)]
fn strip_windows_verbatim_prefix(path: PathBuf) -> PathBuf {
    if let Some(text) = path.to_str() {
        if let Some(unc) = text.strip_prefix(r"\\?\UNC\") {
            return PathBuf::from(format!(r"\\{unc}"));
        }
        if let Some(stripped) = text.strip_prefix(r"\\?\") {
            return PathBuf::from(stripped);
        }
    }
    path
}

#[cfg(not(windows))]
fn strip_windows_verbatim_prefix(path: PathBuf) -> PathBuf {
    path
}

fn normalize_existing_directory(raw: &str) -> Result<PathBuf, String> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Err("输出目录路径不能为空".into());
    }
    if trimmed.contains("://") {
        return Err("仅允许打开本地目录路径".into());
    }
    let candidate = Path::new(trimmed);
    if !candidate.is_absolute() {
        return Err("输出目录必须为本地绝对路径".into());
    }
    let canonical = std::fs::canonicalize(candidate)
        .map_err(|error| format!("输出目录不存在或无法访问：{error}"))?;
    if !canonical.is_dir() {
        return Err("目标路径不是有效的本地目录".into());
    }
    Ok(strip_windows_verbatim_prefix(canonical))
}

#[tauri::command]
fn open_output_directory(window: tauri::Window, path: String) -> Result<(), String> {
    if window.label() != "main" {
        return Err("仅主窗口可打开输出目录".into());
    }
    let dir = normalize_existing_directory(&path)?;
    #[cfg(windows)]
    {
        std::process::Command::new("explorer.exe")
            .arg(&dir)
            .spawn()
            .map_err(|error| format!("无法打开文件资源管理器：{error}"))?;
        Ok(())
    }
    #[cfg(not(windows))]
    {
        let _ = dir;
        Err("当前仅支持在 Windows 桌面端打开输出目录".into())
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(backend::Service::default())
        .manage(env::BootstrapState::default())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_fs::init())
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            greet,
            default_output_directory,
            open_output_directory,
            backend::backend_connect,
            env::bootstrap_python,
            env::use_python_for_env,
            env::env_status
        ])
        .build(tauri::generate_context!())
        .expect("error while running tauri application")
        .run(|app, event| {if matches!(event, tauri::RunEvent::Exit) {backend::shutdown(app.state::<backend::Service>().inner());}});
}

#[cfg(test)]
mod tests {
    use super::normalize_existing_directory;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn unique_temp_path(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        std::env::temp_dir().join(format!(
            "simlibs_open_dir_{label}_{}_{}",
            std::process::id(),
            nanos
        ))
    }

    #[test]
    fn accepts_existing_directory_with_forward_slashes_and_strips_verbatim_prefix() {
        let dir = unique_temp_path("valid");
        std::fs::create_dir_all(&dir).expect("create temp dir");
        let slash_input = dir.to_string_lossy().replace('\\', "/");

        let normalized = normalize_existing_directory(&slash_input)
            .expect("existing directory should be accepted");
        assert!(normalized.is_dir());
        let text = normalized.to_string_lossy();
        assert!(
            !text.starts_with(r"\\?\"),
            "normalized path must not keep verbatim prefix: {text}"
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_empty_and_whitespace_paths() {
        assert!(normalize_existing_directory("").is_err());
        assert!(normalize_existing_directory("   \t\n  ").is_err());
    }

    #[test]
    fn rejects_nonexistent_path() {
        let missing = unique_temp_path("missing");
        let err = normalize_existing_directory(&missing.to_string_lossy())
            .expect_err("nonexistent path must be rejected");
        assert!(err.contains("不存在或无法访问"), "unexpected error: {err}");
    }

    #[test]
    fn rejects_regular_file() {
        let dir = unique_temp_path("file_parent");
        std::fs::create_dir_all(&dir).expect("create temp parent");
        let file = dir.join("sample.txt");
        std::fs::write(&file, b"ok").expect("write temp file");

        let err = normalize_existing_directory(&file.to_string_lossy())
            .expect_err("regular file must be rejected");
        assert!(err.contains("不是有效的本地目录"), "unexpected error: {err}");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rejects_url_and_relative_paths() {
        assert!(normalize_existing_directory("https://example.com").is_err());
        assert!(normalize_existing_directory("file:///C:/Windows").is_err());
        assert!(normalize_existing_directory(".").is_err());
        assert!(normalize_existing_directory("outputs").is_err());
    }

    #[cfg(windows)]
    #[test]
    fn strips_windows_unc_verbatim_prefix() {
        let stripped = super::strip_windows_verbatim_prefix(PathBuf::from(r"\\?\UNC\server\share\outputs"));
        assert_eq!(stripped, PathBuf::from(r"\\server\share\outputs"));
    }
}
