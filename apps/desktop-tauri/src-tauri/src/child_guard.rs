//! 子进程生命周期守卫。
//!
//! Windows 下把 Python 子进程放进带 `KILL_ON_JOB_CLOSE` 的 Job Object：
//! 即使主进程被强制结束，或自动更新安装器调用 `std::process::exit`，
//! 操作系统也会随主进程句柄关闭终止子进程，避免 runtime/workbench 残留锁住
//! 安装目录里的 Python DLL，导致更新安装失败。

use std::process::Child;

#[cfg(windows)]
mod platform {
    use super::Child;
    use std::ffi::c_void;
    use std::mem::size_of;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
        SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_SET_QUOTA, PROCESS_TERMINATE};

    pub struct ChildGuard {
        job: isize,
    }

    impl ChildGuard {
        fn none() -> Self {
            Self { job: 0 }
        }

        pub fn attach(child: &Child) -> Self {
            unsafe {
                let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if job.is_null() {
                    eprintln!("[child-guard] CreateJobObjectW failed");
                    return Self::none();
                }
                let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let configured = SetInformationJobObject(
                    job,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const c_void,
                    size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if configured == 0 {
                    eprintln!(
                        "[child-guard] SetInformationJobObject failed: {}",
                        std::io::Error::last_os_error()
                    );
                    CloseHandle(job);
                    return Self::none();
                }
                let process = OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, 0, child.id());
                if process.is_null() {
                    eprintln!(
                        "[child-guard] OpenProcess failed: {}",
                        std::io::Error::last_os_error()
                    );
                    CloseHandle(job);
                    return Self::none();
                }
                let assigned = AssignProcessToJobObject(job, process);
                CloseHandle(process);
                if assigned == 0 {
                    eprintln!(
                        "[child-guard] AssignProcessToJobObject failed: {}",
                        std::io::Error::last_os_error()
                    );
                    CloseHandle(job);
                    return Self::none();
                }
                Self { job: job as isize }
            }
        }

        pub fn terminate(&self) {
            if self.job != 0 {
                unsafe {
                    TerminateJobObject(self.job as HANDLE, 1);
                }
            }
        }
    }

    impl Drop for ChildGuard {
        fn drop(&mut self) {
            if self.job != 0 {
                unsafe {
                    CloseHandle(self.job as HANDLE);
                }
                self.job = 0;
            }
        }
    }
}

#[cfg(not(windows))]
mod platform {
    use super::Child;

    pub struct ChildGuard;

    impl ChildGuard {
        pub fn attach(_child: &Child) -> Self {
            Self
        }

        pub fn terminate(&self) {}
    }
}

pub use platform::ChildGuard;

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};
    use std::time::{Duration, Instant};

    #[test]
    fn dropping_guard_terminates_child_process() {
        let mut child = Command::new("cmd")
            .args(["/C", "ping", "-n", "30", "127.0.0.1"])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .expect("spawn test child");
        let guard = ChildGuard::attach(&child);
        drop(guard);
        let deadline = Instant::now() + Duration::from_secs(3);
        let mut exited = false;
        while Instant::now() < deadline {
            if matches!(child.try_wait(), Ok(Some(_))) {
                exited = true;
                break;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        if !exited {
            let _ = child.kill();
            let _ = child.wait();
        }
        assert!(exited, "closing Job Object should terminate the child");
    }
}