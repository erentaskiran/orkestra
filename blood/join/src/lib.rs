//! The safe side of the painter. No other module may declare its functions.
pub mod paint;

use std::ffi::{CStr, c_char};

/// A Blood function stopped itself (bounds, overflow, assert). Its result must not be used.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HotError {
    Trap { code: i32, what: String },
    Abi { want: u32, got: u32 },
}

pub(crate) fn trap(code: i32, msg: *const c_char) -> Result<(), HotError> {
    if code == 0 {
        return Ok(());
    }
    let what = if msg.is_null() {
        String::new()
    } else {
        unsafe { CStr::from_ptr(msg) }
            .to_string_lossy()
            .into_owned()
    };
    Err(HotError::Trap { code, what })
}
