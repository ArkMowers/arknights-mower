//! One Worker owns a Wasm session and transfers a single input snapshot.
//! Prepare an input, write that many bytes, execute, then copy the output before
//! preparing another input. Only the library allocates or frees Rust memory.
use crate::{Detail, Engine, engine::record::Columns};
use serde::Serialize;
use serde_json::Value;
use std::{
    panic::{AssertUnwindSafe, catch_unwind},
    ptr,
};

mod recorded;
#[cfg(test)]
mod tests;

#[derive(Default)]
pub struct Session {
    engine: Option<Engine>,
    bytes: Vec<u8>,
    prepared: bool,
    columns: Option<Columns>,
}

#[derive(Serialize)]
#[serde(rename_all = "lowercase")]
enum Reply<T> {
    Result(T),
    Error(String),
}

fn write_result(bytes: &mut Vec<u8>, result: impl Serialize) -> Result<(), String> {
    bytes.clear();
    serde_json::to_writer(bytes, &Reply::Result(result)).map_err(|e| e.to_string())
}

impl Session {
    fn execute(&mut self, operation: u32) -> Result<(), String> {
        match operation {
            0 if self.engine.is_none() => {
                self.engine = Some(Engine::load_game_data(&self.bytes)?);
                write_result(&mut self.bytes, Value::Null)
            }
            0 => Err("游戏数据已经加载".into()),
            3 => {
                let engine = self.engine.as_ref().ok_or("请先加载游戏数据")?;
                let plan = engine.read_plan(&self.bytes)?;
                let report = engine.simulate(plan, Detail::Full)?;
                if report.metadata["success"] != true {
                    return write_result(&mut self.bytes, report.metadata);
                }
                recorded::write(&mut self.bytes, &report)?;
                self.columns = Some(report.columns);
                Ok(())
            }
            _ => Err("未知的演算接口操作".into()),
        }
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn riic_abi_version() -> u32 {
    2
}

#[unsafe(no_mangle)]
pub extern "C" fn riic_new() -> *mut Session {
    Box::into_raw(Box::default())
}

/// Reserve len writable bytes. Zero discards the previous response.
/// A null pointer indicates allocation failure.
///
/// # Safety
/// The session must be null or an exclusively owned live handle from riic_new.
/// No previous input or output pointer may be used after this call.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn riic_prepare(session: *mut Session, len: usize) -> *mut u8 {
    let Some(session) = (unsafe { session.as_mut() }) else {
        return ptr::null_mut();
    };
    session.prepared = false;
    session.bytes = Vec::new();
    session.columns = None;
    if session.bytes.try_reserve_exact(len).is_err() {
        return ptr::null_mut();
    }
    session.bytes.resize(len, 0);
    session.prepared = true;
    session.bytes.as_mut_ptr()
}

/// Operation 0 loads the catalog (zero bytes selects the bundled data).
/// Operation 3 reads a JSON plan and settings, returning JSON with column views on success.
/// The views remain valid until prepare or free. Zero invalidates the session.
///
/// # Safety
/// The session must be null or an exclusively owned live handle from riic_new.
/// The caller must finish writing the input before executing.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn riic_execute(session: *mut Session, operation: u32) -> usize {
    let Some(session) = (unsafe { session.as_mut() }) else {
        return 0;
    };
    if !std::mem::take(&mut session.prepared) {
        return 0;
    }
    // A panic must not unwind across this boundary. A Wasm trap terminates the run.
    catch_unwind(AssertUnwindSafe(|| {
        if let Err(error) = session.execute(operation) {
            session.bytes.clear();
            if serde_json::to_writer(&mut session.bytes, &Reply::<Value>::Error(error)).is_err() {
                return 0;
            }
        }
        session.bytes.len()
    }))
    .unwrap_or(0)
}

/// # Safety
/// The session must be null or a live handle from riic_new. Read only the number
/// of bytes returned by riic_execute, before the next mutable operation.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn riic_output(session: *const Session) -> *const u8 {
    unsafe { session.as_ref() }.map_or(ptr::null(), |session| session.bytes.as_ptr())
}

/// # Safety
/// The session must be null or an exclusively owned live handle from riic_new.
/// Release it at most once. Its buffer expires with it.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn riic_free(session: *mut Session) {
    if !session.is_null() {
        unsafe { drop(Box::from_raw(session)) };
    }
}
