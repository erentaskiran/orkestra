//! The painter as a guest in a foreign process.
use ork_hot::paint::*;
use std::ffi::c_void;

unsafe extern "C" {
    fn mmap(a: *mut c_void, n: usize, prot: i32, flags: i32, fd: i32, off: i64) -> *mut c_void;
    fn mprotect(a: *mut c_void, n: usize, prot: i32) -> i32;
    fn munmap(a: *mut c_void, n: usize) -> i32;
    fn orkpaint_draw(
        p: *mut u8,
        n: usize,
        v: *const View,
        l: *const Lane,
        ln: usize,
        b: *const Bar,
        bn: usize,
        t: *const Tick,
        tn: usize,
        c: *const u32,
        cn: usize,
    ) -> u32;
    fn orkpaint_last_trap_code() -> i32;
}

fn view(w: u32) -> View {
    View {
        from: 0.0,
        pixels_per_ms: 1.0,
        width: w,
        stride: w,
        first_row: 0,
        background: 0xff000000,
        min_tick: 1.0,
        radius: 2.0,
    }
}
fn scene() -> Scene {
    Scene {
        lanes: vec![Lane {
            ticks: 2,
            bars: 1,
            top: 1.0,
            height: 6.0,
            longest: 9,
            ..Default::default()
        }],
        bars: vec![Bar {
            from: 2,
            to: 30,
            color: 0,
        }],
        ticks: vec![
            Tick {
                at: 5,
                length: 0,
                color: 1,
                tall: 200,
                unused: 0,
            },
            Tick {
                at: 9,
                length: 9,
                color: 1,
                tall: 90,
                unused: 0,
            },
        ],
        colors: vec![0xff404040, 0xc0ffffff],
    }
}
fn status(key: &str) -> String {
    std::fs::read_to_string("/proc/self/status")
        .unwrap()
        .lines()
        .find(|l| l.starts_with(key))
        .unwrap()
        .to_string()
}

#[test]
fn changes_nothing_in_the_process() {
    let state = || ["SigCgt", "SigBlk"].map(status);
    let before = state();
    let p = Painter::new().unwrap();
    let mut px = vec![0u32; 32 * 8];
    p.rows(&mut px, view(32), &scene()).unwrap();
    assert_eq!(state(), before, "no signal handler or mask of its own");
    assert!(px.contains(&0xff404040));
}

#[test]
fn refusals_are_errors() {
    let p = Painter::new().unwrap();
    let mut px = vec![7u32; 32 * 8];
    assert_eq!(
        p.rows(
            &mut px,
            View {
                width: 3,
                ..view(32)
            },
            &scene()
        ),
        Err(PaintError::View)
    );
    assert_eq!(
        p.rows(&mut px[..33], view(32), &scene()),
        Err(PaintError::View)
    );
    let mut s = scene();
    s.lanes[0].ticks = 3;
    assert_eq!(p.rows(&mut px, view(32), &s), Err(PaintError::Scene));
    assert!(px.iter().all(|&x| x == 7));
    assert_eq!(p.rows(&mut [], view(32), &Scene::default()), Ok(()));
}

/// Safe Rust can't pass overlapping slices. Done by hand it traps: the call ends, not the process,
/// and each thread has its own trap record.
#[test]
fn a_trap_ends_the_call_only() {
    let mut px = vec![0u32; 32 * 8];
    let s = scene();
    let n = px.len();
    let bad = |px: *mut u32| unsafe {
        let r = orkpaint_draw(
            px.cast(),
            n * 4,
            &view(32),
            s.lanes.as_ptr(),
            1,
            s.bars.as_ptr(),
            1,
            s.ticks.as_ptr(),
            2,
            px.cast_const(),
            2,
        );
        (r, orkpaint_last_trap_code())
    };
    let p = Painter::new().unwrap();
    for _ in 0..20_000 {
        let (r, code) = bad(px.as_mut_ptr());
        assert!(r == 0 && code != 0);
    }
    assert_eq!(p.rows(&mut px, view(32), &s), Ok(()));
    std::thread::scope(|t| {
        for i in 0..4 {
            let bad = &bad;
            let mut mine = vec![0u32; n];
            t.spawn(move || {
                for _ in 0..2000 {
                    if i % 2 == 0 {
                        assert_eq!(bad(mine.as_mut_ptr()).0, 0)
                    }
                    assert_eq!(p.rows(&mut mine, view(32), &scene()), Ok(()));
                }
            });
        }
    });
}

/// Memory with a page behind it that nobody may touch.
struct Fence {
    base: *mut u8,
    all: usize,
    n: usize,
}
impl Fence {
    fn new(n: usize) -> Self {
        let all = n.next_multiple_of(4096) + 4096;
        unsafe {
            let base = mmap(std::ptr::null_mut(), all, 3, 0x22, -1, 0).cast::<u8>();
            assert!(base as isize != -1 && mprotect(base.add(all - 4096).cast(), 4096, 0) == 0);
            Fence { base, all, n }
        }
    }
    fn at(&self) -> *mut u8 {
        unsafe { self.base.add(self.all - 4096 - self.n) }
    }
}
impl Drop for Fence {
    fn drop(&mut self) {
        unsafe { munmap(self.base.cast(), self.all) };
    }
}

/// Random views and scenes, also senseless ones, with every list at the end of its memory.
/// `SEED` gives others.
#[test]
fn random_scenes_stay_in_their_memory() {
    let mut x: u64 = std::env::var("SEED").map_or(88172645463325252, |s| s.parse().unwrap());
    let mut r = move || {
        x ^= x << 13;
        x ^= x >> 7;
        x ^= x << 17;
        x
    };
    let (mut done, mut refused) = (0, 0);
    for _ in 0..20_000 {
        let wild = r() % 4 == 0;
        let mut u = |n: u64| {
            (if wild && r() % 5 == 0 {
                [
                    0,
                    u32::MAX as u64,
                    1 << 31,
                    0x7fc00000,
                    0x7f800000,
                    0xff800000,
                ][(r() % 6) as usize]
            } else {
                r() % n
            }) as u32
        };
        let (w, rows) = (8 + u(90) % 5000, u(30) % 300);
        let stride = w + u(3) % 9;
        let v = View {
            from: u(400) as f64 - 100.0,
            pixels_per_ms: f32::from_bits(0x3c000000u32.wrapping_add(u(0x4000000))) as f64,
            width: w,
            stride,
            first_row: u(20),
            background: u(1 << 32),
            min_tick: u(40) as f32 / 9.0,
            radius: u(50) as f32 / 7.0,
        };
        let (nt, nb, nl, nc) = (u(40) % 99, u(6) % 99, u(5) % 99, u(5) % 99);
        let ticks: Vec<Tick> = (0..nt)
            .map(|i| Tick {
                at: (i * 9).wrapping_add(u(9)),
                length: u(60),
                color: u(5) as u16,
                tall: u(256) as u8,
                unused: 0,
            })
            .collect();
        let bars: Vec<Bar> = (0..nb)
            .map(|_| Bar {
                from: u(300),
                to: u(400),
                color: u(5),
            })
            .collect();
        let lanes: Vec<Lane> = (0..nl)
            .map(|_| {
                let f = u(1 + nt as u64);
                Lane {
                    first_tick: f,
                    ticks: u(1 + nt.saturating_sub(f) as u64),
                    first_bar: 0,
                    bars: u(1 + nb as u64),
                    top: if wild {
                        f32::from_bits(u(1 << 32))
                    } else {
                        u(900) as f32 / 20.0 - 9.0
                    },
                    height: u(200) as f32 / 11.0,
                    longest: 60,
                    unused: 0,
                }
            })
            .collect();
        let colors: Vec<u32> = (0..nc).map(|_| u(1 << 32)).collect();
        fn fence<T: Copy>(v: &[T]) -> Fence {
            let f = Fence::new(size_of_val(v));
            unsafe { std::ptr::copy_nonoverlapping(v.as_ptr().cast::<u8>(), f.at(), f.n) };
            f
        }
        let (t, b, l, c) = (fence(&ticks), fence(&bars), fence(&lanes), fence(&colors));
        let px = Fence::new(((stride as usize * rows as usize) * 4).min(40 << 20));
        let (s, code) = unsafe {
            (
                orkpaint_draw(
                    px.at(),
                    px.n,
                    &v,
                    l.at().cast(),
                    lanes.len(),
                    b.at().cast(),
                    bars.len(),
                    t.at().cast(),
                    ticks.len(),
                    c.at().cast(),
                    colors.len(),
                ),
                orkpaint_last_trap_code(),
            )
        };
        assert!(code == 0 && (1..=3).contains(&s), "trap {code} {v:?}");
        if s == 1 { done += 1 } else { refused += 1 }
    }
    assert!(
        done > 100 && refused > 100,
        "{done} painted, {refused} refused"
    );
}
