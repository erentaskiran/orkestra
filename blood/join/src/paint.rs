//! Draws the time view into pixels of the caller. No state, no threads of its own.
use crate::{HotError, trap};
use std::ffi::c_char;

const ABI: u32 = 1;

#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Tick {
    pub at: u32,
    pub length: u32,
    pub color: u16,
    pub tall: u8,
    pub unused: u8,
}
#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Bar {
    pub from: u32,
    pub to: u32,
    pub color: u32,
}
#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Lane {
    pub first_tick: u32,
    pub ticks: u32,
    pub first_bar: u32,
    pub bars: u32,
    pub top: f32,
    pub height: f32,
    pub longest: u32,
    pub unused: u32,
}
#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct View {
    pub from: f64,
    pub pixels_per_ms: f64,
    pub width: u32,
    pub stride: u32,
    pub first_row: u32,
    pub background: u32,
    pub min_tick: f32,
    pub radius: f32,
}
const _: () = assert!(
    size_of::<Tick>() == 12
        && size_of::<Bar>() == 12
        && size_of::<Lane>() == 32
        && size_of::<View>() == 40
);

unsafe extern "C" {
    fn orkpaint_abi() -> u32;
    fn orkpaint_draw(
        pixels: *mut u8,
        pixels_len: usize,
        view: *const View,
        lanes: *const Lane,
        lanes_len: usize,
        bars: *const Bar,
        bars_len: usize,
        ticks: *const Tick,
        ticks_len: usize,
        colors: *const u32,
        colors_len: usize,
    ) -> u32;
    fn orkpaint_last_trap_code() -> i32;
    fn orkpaint_last_trap_msg() -> *const c_char;
}

#[derive(Debug, Clone, Default)]
pub struct Scene {
    pub lanes: Vec<Lane>,
    pub bars: Vec<Bar>,
    pub ticks: Vec<Tick>,
    pub colors: Vec<u32>,
}

/// The scene or the view was refused, nothing is painted.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PaintError {
    View,
    Scene,
    Hot(HotError),
}

/// Proof that the linked library has the layout of this file.
#[derive(Clone, Copy)]
pub struct Painter(());

impl Painter {
    pub fn new() -> Result<Self, HotError> {
        let got = unsafe { orkpaint_abi() };
        if got == ABI {
            Ok(Painter(()))
        } else {
            Err(HotError::Abi { want: ABI, got })
        }
    }

    /// Paints the rows from `view.first_row` on that `pixels` holds. Any number of threads may do
    /// this at once, each with its own rows (`pixels.par_chunks_mut(rows * stride)`).
    pub fn rows(&self, pixels: &mut [u32], view: View, s: &Scene) -> Result<(), PaintError> {
        // SAFETY: every pointer comes with its length from a live slice, `pixels` is ours alone,
        // the layouts are checked above, and nothing is kept after the call.
        let (status, code) = unsafe {
            let status = orkpaint_draw(
                pixels.as_mut_ptr().cast(),
                size_of_val(pixels),
                &view,
                s.lanes.as_ptr(),
                s.lanes.len(),
                s.bars.as_ptr(),
                s.bars.len(),
                s.ticks.as_ptr(),
                s.ticks.len(),
                s.colors.as_ptr(),
                s.colors.len(),
            );
            (status, orkpaint_last_trap_code())
        };
        trap(
            code,
            if code == 0 {
                std::ptr::null()
            } else {
                unsafe { orkpaint_last_trap_msg() }
            },
        )
        .map_err(PaintError::Hot)?;
        match status {
            1 => Ok(()),
            2 => Err(PaintError::View),
            3 => Err(PaintError::Scene),
            _ => Err(PaintError::Hot(HotError::Trap {
                code: 0,
                what: "no status".into(),
            })),
        }
    }
}
