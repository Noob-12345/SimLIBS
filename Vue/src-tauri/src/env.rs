// Managed Python runtime bootstrap (Windows): conda-first, winget fallback,
// manual interpreter as the last resort. Only default-candidate interpreters
// can reach this module; an explicitly selected Python is never modified.
// Progress goes to the frontend through the `env-progress` event, and every
// long step streams its child output into state_dir/bootstrap.log so failures
// carry bounded evidence instead of silent exits.
use serde::Serialize;
use std::{ffi::OsString, fs, io::{Read, Seek, Write}, path::{Path, PathBuf}, process::{Command, Stdio}, sync::Mutex, thread, time::{Duration, Instant, SystemTime, UNIX_EPOCH}};
use tauri::{AppHandle, Emitter, Manager};

pub const PYTHON_SPEC: &str = "3.11";
const WINGET_PACKAGE: &str = "Python.Python.3.11";
// Same import surface the backend diagnostics check; server.py fails at import
// time when any of these is missing, so the probe must pass before relaunch.
const IMPORT_PROBE: &str = "import numpy,pandas,scipy,matplotlib,PIL,requests,bs4,selenium,webdriver_manager";

const TUNA_PYPI_INDEX: &str = "https://pypi.tuna.tsinghua.edu.cn/simple";
const TUNA_PYPI_HOST: &str = "pypi.tuna.tsinghua.edu.cn";
const TUNA_CONDA_MAIN: &str = "https://mirrors.tuna.tsinghua.edu.cn/anaconda/pkgs/main";
const TUNA_CONDA_MSYS2: &str = "https://mirrors.tuna.tsinghua.edu.cn/anaconda/pkgs/msys2";

#[derive(Clone, Serialize)]
pub struct EnvProgress { pub phase: String, pub detail: String, pub state: String }
#[derive(Default)]
pub struct Bootstrap { pub running: bool, pub last: Option<EnvProgress> }
pub type BootstrapState = Mutex<Bootstrap>;

// The managed environment is created either as a conda prefix (python.exe at
// the prefix root) or as a Windows venv (python.exe under Scripts/). Resolving
// both layouts keeps bootstrap and launch in sync after creation.
pub fn managed_python_paths(directory: &Path) -> [PathBuf; 2] {
    let managed = directory.join("runtime").join("simlibs-env");
    [managed.join("python.exe"), managed.join("Scripts").join("python.exe")]
}

pub fn managed_python(directory: &Path) -> PathBuf {
    managed_python_paths(directory).into_iter().find(|path| path.is_file()).unwrap_or_else(|| managed_python_paths(directory)[0].clone())
}

pub fn is_managed_python(directory: &Path, path: &Path) -> bool {
    managed_python_paths(directory).iter().any(|candidate| paths_equal_ignore_case(candidate, path))
}

fn paths_equal_ignore_case(a: &Path, b: &Path) -> bool {
    // Windows treats paths case-insensitively; compare full path text so a
    // saved config value written with different casing still matches.
    a.to_string_lossy().eq_ignore_ascii_case(&b.to_string_lossy())
}

// Microsoft Store ships zero-byte python.exe placeholders under
// %LOCALAPPDATA%\Microsoft\WindowsApps that cannot execute; they must never
// be treated as a usable interpreter.
pub fn is_windows_apps_stub(path: &Path) -> bool {
    let text: String = path.to_string_lossy().chars().map(|c| if c == '/' { '\\' } else { c }).collect();
    text.to_ascii_lowercase().contains("microsoft\\windowsapps")
}

fn emit(app: &AppHandle, phase: &str, detail: &str, state: &str) {
    let progress = EnvProgress { phase: phase.into(), detail: detail.into(), state: state.into() };
    if let Ok(mut guard) = app.state::<BootstrapState>().lock() { guard.last = Some(progress.clone()) }
    let _ = app.emit("env-progress", progress);
}

#[cfg(windows)]
fn hide(command: &mut Command) { use std::os::windows::process::CommandExt; command.creation_flags(0x08000000); }
#[cfg(not(windows))]
fn hide(_: &mut Command) {}

fn log_write(directory: &Path, phase: &str) -> Result<fs::File, String> {
    let mut file = fs::OpenOptions::new().create(true).append(true).open(directory.join("bootstrap.log")).map_err(|e| format!("引导日志打开失败：{e}"))?;
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
    let _ = writeln!(file, "===== {phase} · unix {seconds} =====");
    Ok(file)
}

fn log_tail(path: &Path, limit: u64) -> String {
    let mut file = match fs::File::open(path) { Ok(file) => file, Err(_) => return String::new() };
    let length = file.metadata().map(|m| m.len()).unwrap_or(0);
    let _ = file.seek(std::io::SeekFrom::Start(length.saturating_sub(limit)));
    let mut bytes = Vec::new();
    let _ = file.take(limit).read_to_end(&mut bytes);
    String::from_utf8_lossy(&bytes).lines().rev().take(4).collect::<Vec<_>>().into_iter().rev().collect::<Vec<_>>().join(" | ")
}

fn run_logged(mut command: Command, directory: &Path, phase: &str, deadline: Duration) -> Result<(), String> {
    let log = directory.join("bootstrap.log");
    let file = log_write(directory, phase)?;
    let stdout = file.try_clone().map_err(|e| format!("引导日志复制失败：{e}"))?;
    command.stdin(Stdio::null()).stdout(stdout).stderr(file); hide(&mut command);
    let mut child = command.spawn().map_err(|e| format!("{phase}启动失败：{e}"))?;
    let start = Instant::now();
    loop {
        match child.try_wait().map_err(|e| format!("{phase}状态读取失败：{e}"))? {
            Some(status) => return if status.success() { Ok(()) } else {
                let evidence = log_tail(&log, 2048);
                Err(format!("{phase}失败（退出码 {}）：{}", status.code().unwrap_or(-1), if evidence.is_empty() { format!("日志：{}", log.display()) } else { evidence }))
            },
            None if start.elapsed() > deadline => { let _ = child.kill(); let _ = child.wait(); return Err(format!("{phase}超时（超过 {} 秒）；日志：{}", deadline.as_secs(), log.display())) },
            None => thread::sleep(Duration::from_millis(120)),
        }
    }
}

fn capture(mut command: Command, timeout: Duration) -> Option<String> {
    command.stdin(Stdio::null()).stderr(Stdio::null()); hide(&mut command);
    let mut child = command.stdout(Stdio::piped()).spawn().ok()?;
    let start = Instant::now();
    let status = loop {
        match child.try_wait().ok().flatten() {
            Some(status) => break status,
            None if start.elapsed() > timeout => { let _ = child.kill(); let _ = child.wait(); return None }
            None => thread::sleep(Duration::from_millis(80)),
        }
    };
    if !status.success() { return None }
    let mut text = String::new();
    child.stdout.take()?.read_to_string(&mut text).ok()?;
    Some(text.trim().to_string())
}

pub fn probe_imports(python: &Path) -> Result<(), String> {
    let mut command = Command::new(python); command.args(["-B", "-c", IMPORT_PROBE]);
    match capture(command, Duration::from_secs(12)) { Some(_) => Ok(()), None => Err("后端依赖导入探测未通过".into()) }
}

fn conda_ok(conda: &Path) -> bool {
    let mut command = Command::new(conda); command.arg("--version");
    capture(command, Duration::from_secs(15)).is_some()
}

fn find_conda() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(text) = capture({ let mut command = Command::new("where"); command.arg("conda"); command }, Duration::from_secs(10)) {
        for line in text.lines() { let path = PathBuf::from(line.trim()); if path.is_file() { candidates.push(path) } }
    }
    let mut push_root = |root: &str| { for name in ["Anaconda3", "anaconda3", "Miniconda3", "miniconda3", "Anaconda", "Miniconda"] { candidates.push(Path::new(root).join(name).join("Scripts").join("conda.exe")) } };
    if let Ok(home) = std::env::var("USERPROFILE") { push_root(&home) }
    if let Ok(data) = std::env::var("ProgramData") { push_root(&data) }
    for root in ["C:\\", "D:\\", "E:\\"] { push_root(root) }
    candidates.into_iter().find(|path| conda_ok(path))
}

fn find_winget() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(local) = std::env::var("LOCALAPPDATA") { candidates.push(PathBuf::from(&local).join("Microsoft").join("WindowsApps").join("winget.exe")) }
    if let Some(text) = capture({ let mut command = Command::new("where"); command.arg("winget"); command }, Duration::from_secs(10)) {
        for line in text.lines() { let path = PathBuf::from(line.trim()); if path.is_file() { candidates.push(path) } }
    }
    candidates.into_iter().find(|path| { let mut command = Command::new(path); command.arg("--version"); capture(command, Duration::from_secs(20)).is_some() })
}

// A real, runnable interpreter must be Python >= 3.10 (simLIBS-2.0.3 syntax)
// and must not be a Microsoft Store zero-byte placeholder.
fn python_version_ok(python: &Path) -> bool {
    let mut command = Command::new(python);
    command.args(["-B", "-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"]);
    capture(command, Duration::from_secs(10)).is_some()
}

fn accept_candidate(candidate: PathBuf) -> Option<PathBuf> {
    if is_windows_apps_stub(&candidate) || !candidate.is_file() { return None }
    if python_version_ok(&candidate) { Some(candidate) } else { None }
}

fn locate_installed_python() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    // 1. Standard per-user and per-machine Python 3.11 install locations.
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        candidates.push(PathBuf::from(&local).join("Programs").join("Python").join("Python311").join("python.exe"));
    }
    candidates.push(PathBuf::from(r"C:\Program Files\Python311\python.exe"));
    // 2. The py launcher's pinned 3.11.
    if let Some(text) = capture({ let mut command = Command::new("py"); command.args(["-3.11", "-c", "import sys;print(sys.executable)"]); command }, Duration::from_secs(20)) {
        candidates.push(PathBuf::from(text.lines().next().unwrap_or("").trim()));
    }
    // 3. Scanned Python3* directories, newest first.
    let mut scanned: Vec<PathBuf> = Vec::new();
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        scanned.push(PathBuf::from(&local).join("Programs").join("Python"));
    }
    scanned.push(PathBuf::from(r"C:\Program Files"));
    scanned.push(Path::new(r"C:\").to_path_buf());
    for root in scanned {
        if !root.is_dir() { continue }
        let mut dirs: Vec<(u32, PathBuf)> = match fs::read_dir(&root) {
            Ok(entries) => entries.flatten().filter_map(|entry| {
                let path = entry.path();
                let name = entry.file_name().to_string_lossy().to_string();
                let version = name.trim_start_matches("Python3").parse::<u32>().ok();
                if name.starts_with("Python3") && path.is_dir() { Some((version.unwrap_or(0), path)) } else { None }
            }).collect(),
            Err(_) => Vec::new(),
        };
        dirs.sort_by(|a, b| b.0.cmp(&a.0));
        for (_version, dir) in dirs { candidates.push(dir.join("python.exe")) }
    }
    // 4. py -3 and PATH python, skipping WindowsApps stubs.
    if let Some(text) = capture({ let mut command = Command::new("py"); command.args(["-3", "-c", "import sys;print(sys.executable)"]); command }, Duration::from_secs(20)) {
        candidates.push(PathBuf::from(text.lines().next().unwrap_or("").trim()));
    }
    if let Some(text) = capture({ let mut command = Command::new("where"); command.arg("python"); command }, Duration::from_secs(10)) {
        for line in text.lines() { candidates.push(PathBuf::from(line.trim())) }
    }
    for candidate in candidates { if let Some(accepted) = accept_candidate(candidate) { return Some(accepted) } }
    None
}

enum Outcome { Done, WaitingManual }

// After conda create or python -m venv, re-resolve the interpreter so the real
// generated path (conda prefix root or Windows Scripts/) is used for pip.
fn resolve_managed_python(directory: &Path) -> Result<PathBuf, String> {
    let python = managed_python(directory);
    if python.is_file() { return Ok(python) }
    let checked = managed_python_paths(directory).iter().map(|path| path.display().to_string()).collect::<Vec<_>>().join("；");
    Err(format!("托管环境解释器未生成：已检查 {checked}；请核对引导日志 {}", directory.join("bootstrap.log").display()))
}


fn pip_install_args(requirements: &Path, use_tuna: bool) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "-m".into(), "pip".into(), "install".into(), "--disable-pip-version-check".into(), "--no-input".into(),
    ];
    if use_tuna {
        args.extend(["-i".into(), TUNA_PYPI_INDEX.into(), "--trusted-host".into(), TUNA_PYPI_HOST.into()]);
    }
    args.extend(["-r".into(), requirements.as_os_str().into()]);
    args
}

fn conda_create_args(managed: &Path, use_tuna: bool) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "create".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(),
        format!("python={PYTHON_SPEC}").into(),
    ];
    if use_tuna {
        args.extend(["--override-channels".into(), "-c".into(), TUNA_CONDA_MAIN.into(), "-c".into(), TUNA_CONDA_MSYS2.into()]);
    }
    args
}

fn conda_install_pip_args(managed: &Path, use_tuna: bool) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "install".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(), "pip".into(),
    ];
    if use_tuna {
        args.extend(["--override-channels".into(), "-c".into(), TUNA_CONDA_MAIN.into(), "-c".into(), TUNA_CONDA_MSYS2.into()]);
    }
    args
}


fn bootstrap_flow(app: &AppHandle, source: Option<PathBuf>) -> Result<Outcome, String> {
    let directory = crate::backend::state_dir(app)?;
    fs::create_dir_all(&directory).map_err(|e| format!("应用数据目录创建失败：{}", e))?;
    let managed = directory.join("runtime").join("simlibs-env");
    let requirements = crate::backend::resources(app)?.join("requirements.txt");
    if !requirements.is_file() { return Err(format!("backend 资源缺少 requirements.txt：{}", requirements.display())) }
    // A partial or broken managed environment is our own artifact; rebuild it from scratch.
    if managed.exists() { let _ = fs::remove_dir_all(&managed); }
    fs::create_dir_all(directory.join("runtime")).map_err(|e| format!("托管环境目录创建失败：{}", e))?;
    let mut from_base: Option<PathBuf> = None;
    match source {
        Some(base) => from_base = Some(base),
        None => {
            emit(app, "conda", "正在检测本机 conda…", "running");
            if let Some(conda) = find_conda() {
                emit(app, "conda", &format!("使用 conda：{}；正在创建专用环境（可能需要几分钟）…", conda.display()), "running");
                let mut command = Command::new(&conda);
                command.args(conda_create_args(&managed, true));
                if let Err(_) = run_logged(command, &directory, "创建 conda 环境（清华镜像源）", Duration::from_secs(600)) {
                    let _ = fs::remove_dir_all(&managed);
                    emit(app, "conda", "清华镜像源创建 conda 环境未成功，正在自动回退默认源重试…", "running");
                    let mut command = Command::new(&conda);
                    command.args(conda_create_args(&managed, false));
                    run_logged(command, &directory, "创建 conda 环境（默认源）", Duration::from_secs(600))?;
                }
                let python = resolve_managed_python(&directory)?;
                let mut pip_check = Command::new(&python); pip_check.args(["-m", "pip", "--version"]);
                if capture(pip_check, Duration::from_secs(30)).is_none() {
                    emit(app, "conda", "conda 环境缺少 pip；正在补装…", "running");
                    let mut command = Command::new(&conda);
                    command.args(conda_install_pip_args(&managed, true));
                    if let Err(_) = run_logged(command, &directory, "补装 pip（清华镜像源）", Duration::from_secs(300)) {
                        emit(app, "conda", "清华镜像源补装 pip 未成功，正在自动回退默认源重试…", "running");
                        let mut command = Command::new(&conda);
                        command.args(conda_install_pip_args(&managed, false));
                        run_logged(command, &directory, "补装 pip（默认源）", Duration::from_secs(300))?;
                    }
                }
            } else if let Some(installed) = locate_installed_python() {
                emit(app, "venv", &format!("检测到本机 Python：{}；正在创建托管虚拟环境…", installed.display()), "running");
                from_base = Some(installed);
            } else {
                emit(app, "winget", "未找到 conda 或已安装的 Python；正在检测 winget…", "running");
                match find_winget() {
                    Some(winget) => {
                        emit(app, "winget", &format!("使用 winget 安装 Python {PYTHON_SPEC}（需要联网，可能需要几分钟）…"), "running");
                        let mut command = Command::new(&winget);
                        command.args(["install", "--exact", "--id", WINGET_PACKAGE, "--scope", "user", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]);
                        run_logged(command, &directory, "安装 Python（winget）", Duration::from_secs(900))?;
                        let located = locate_installed_python().ok_or("winget 安装完成后未定位到 python.exe；请在界面中手动选择解释器")?;
                        from_base = Some(located);
                    }
                    None => { emit(app, "no-toolchain", "本机没有可用的 conda 或 winget；请在手动安装 Python 后于界面中选择解释器。", "waiting"); return Ok(Outcome::WaitingManual) }
                }
            }
        }
    }
    if let Some(base) = from_base {
        emit(app, "venv", &format!("正在从 {} 创建托管虚拟环境…", base.display()), "running");
        let mut command = Command::new(&base); command.arg("-m").arg("venv").arg(&managed);
        run_logged(command, &directory, "创建虚拟环境", Duration::from_secs(300))?;
        let python = resolve_managed_python(&directory)?;
        let mut pip_check = Command::new(&python); pip_check.args(["-m", "pip", "--version"]);
        if capture(pip_check, Duration::from_secs(30)).is_none() {
            emit(app, "venv", "虚拟环境缺少 pip；正在通过 ensurepip 补齐…", "running");
            let mut command = Command::new(&python); command.args(["-m", "ensurepip", "--upgrade"]);
            run_logged(command, &directory, "补齐 pip", Duration::from_secs(120))?;
        }
    }
    let python = resolve_managed_python(&directory)?;
    emit(app, "pip", "正在使用清华大学镜像源安装后端依赖（请保持网络可用）…", "running");
    let mut command = Command::new(&python);
    command.args(pip_install_args(&requirements, true));
    if let Err(_) = run_logged(command, &directory, "安装依赖（清华镜像源）", Duration::from_secs(1200)) {
        emit(app, "pip", "清华镜像源安装未成功，正在自动回退官方 PyPI 源重试…", "running");
        let mut command = Command::new(&python);
        command.args(pip_install_args(&requirements, false));
        run_logged(command, &directory, "安装依赖（官方源）", Duration::from_secs(1200))?;
    }
    emit(app, "verify", "正在验证后端依赖导入…", "running");
    probe_imports(&python)?;
    emit(app, "done", "托管 Python 环境已就绪。", "done");
    Ok(Outcome::Done)
}

fn start(state: tauri::State<'_, BootstrapState>, source: Option<PathBuf>, window: &tauri::Window) -> Result<(), String> {
    if window.label() != "main" { return Err("仅主窗口可配置环境".into()) }
    let mut guard = state.lock().map_err(|e| e.to_string())?;
    if guard.running { return Err("环境配置已在进行中".into()) }
    guard.running = true; guard.last = None;
    let app = window.app_handle().clone();
    thread::spawn(move || {
        let result = bootstrap_flow(&app, source);
        if let Err(error) = &result { emit(&app, "failed", error, "failed") }
        if let Ok(mut guard) = app.state::<BootstrapState>().lock() { guard.running = false }
    });
    Ok(())
}

#[tauri::command]
pub fn bootstrap_python(window: tauri::Window, state: tauri::State<'_, BootstrapState>) -> Result<(), String> {
    start(state, None, &window)
}

#[tauri::command]
pub fn use_python_for_env(window: tauri::Window, state: tauri::State<'_, BootstrapState>, python_path: String) -> Result<(), String> {
    let path = PathBuf::from(python_path.trim());
    if !path.is_file() { return Err(format!("所选 Python 解释器不存在：{python_path}")) }
    start(state, Some(path), &window)
}

#[tauri::command]
pub fn env_status(window: tauri::Window, state: tauri::State<'_, BootstrapState>) -> Result<Option<EnvProgress>, String> {
    if window.label() != "main" { return Err("仅主窗口可读取环境状态".into()) }
    let guard = state.lock().map_err(|e| e.to_string())?;
    Ok(guard.last.clone())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn touch(path: &Path) {
        if let Some(parent) = path.parent() { let _ = fs::create_dir_all(parent); }
        let _ = fs::write(path, b"python");
    }

    #[test]
    fn managed_python_follows_conda_and_venv_layouts() {
        let dir = std::env::temp_dir().join(format!("simlibs-managed-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        // Empty directory falls back to the conda layout placeholder.
        assert_eq!(managed_python(&dir), dir.join("runtime").join("simlibs-env").join("python.exe"));
        // conda layout: python.exe at the prefix root.
        let conda = dir.join("runtime").join("simlibs-env").join("python.exe");
        touch(&conda);
        assert_eq!(managed_python(&dir), conda);
        assert!(is_managed_python(&dir, &conda));
        // Windows venv layout: python.exe under Scripts/.
        let _ = fs::remove_dir_all(dir.join("runtime").join("simlibs-env"));
        let venv = dir.join("runtime").join("simlibs-env").join("Scripts").join("python.exe");
        touch(&venv);
        assert_eq!(managed_python(&dir), venv);
        assert!(is_managed_python(&dir, &venv));
        // Windows paths are matched case-insensitively.
        assert!(is_managed_python(&dir, &PathBuf::from(dir.join("runtime").join("SIMLIBS-ENV").join("scripts").join("PYTHON.EXE"))));
        assert!(!is_managed_python(&dir, &dir.join("runtime").join("simlibs-env").join("python3.exe")));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn windows_apps_stub_detection_skips_only_store_placeholders() {
        assert!(is_windows_apps_stub(Path::new(r"C:\Users\alice\AppData\Local\Microsoft\WindowsApps\python.exe")));
        assert!(is_windows_apps_stub(Path::new(r"c:\users\alice\appdata\local\microsoft\windowsapps\python.exe")));
        assert!(!is_windows_apps_stub(Path::new(r"C:\Users\alice\AppData\Local\Programs\Python\Python311\python.exe")));
        assert!(!is_windows_apps_stub(Path::new(r"D:\Anaconda3\python.exe")));
    }

    #[test]

    fn pip_install_args_prefers_tuna_then_falls_back() {
        let req = Path::new(r"C:\temp\requirements.txt");
        let tuna = pip_install_args(req, true);
        let expected_tuna: Vec<OsString> = vec!["-m".into(), "pip".into(), "install".into(), "--disable-pip-version-check".into(), "--no-input".into(), "-i".into(), TUNA_PYPI_INDEX.into(), "--trusted-host".into(), TUNA_PYPI_HOST.into(), "-r".into(), req.as_os_str().into()];
        assert_eq!(tuna, expected_tuna);
        let fallback = pip_install_args(req, false);
        let expected_fallback: Vec<OsString> = vec!["-m".into(), "pip".into(), "install".into(), "--disable-pip-version-check".into(), "--no-input".into(), "-r".into(), req.as_os_str().into()];
        assert_eq!(fallback, expected_fallback);
    }

    #[test]
    fn conda_args_prefer_tuna_then_fall_back() {
        let managed = Path::new(r"C:\temp\env");
        let create_tuna = conda_create_args(managed, true);
        let expected_create_tuna: Vec<OsString> = vec!["create".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(), format!("python={PYTHON_SPEC}").into(), "--override-channels".into(), "-c".into(), TUNA_CONDA_MAIN.into(), "-c".into(), TUNA_CONDA_MSYS2.into()];
        assert_eq!(create_tuna, expected_create_tuna);
        let create_fallback = conda_create_args(managed, false);
        let expected_create_fallback: Vec<OsString> = vec!["create".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(), format!("python={PYTHON_SPEC}").into()];
        assert_eq!(create_fallback, expected_create_fallback);
        let pip_tuna = conda_install_pip_args(managed, true);
        let expected_pip_tuna: Vec<OsString> = vec!["install".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(), "pip".into(), "--override-channels".into(), "-c".into(), TUNA_CONDA_MAIN.into(), "-c".into(), TUNA_CONDA_MSYS2.into()];
        assert_eq!(pip_tuna, expected_pip_tuna);
        let pip_fallback = conda_install_pip_args(managed, false);
        let expected_pip_fallback: Vec<OsString> = vec!["install".into(), "--quiet".into(), "--yes".into(), "-p".into(), managed.as_os_str().into(), "pip".into()];
        assert_eq!(pip_fallback, expected_pip_fallback);
    }

}
