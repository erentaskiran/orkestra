//! The code of the merged works in the day as thin bars, one for each line, some thousands. The window only
//! knows whole pixels, so the painter, a library written in Blood, draws them as one picture with every
//! edge at its exact place. As long as nothing changes, the picture stays the same.
use std::sync::Arc;

use gpui_kit::{Bounds, Corners, Hsla, RenderImage, Rgba, Window, point, px, size};
use image::{Frame, RgbaImage};
use ork_hot::paint::{Bar, Lane, Painter, Scene, View};

use super::pen;

/// The painter counts its places as times in whole numbers: so many for one pixel.
const PARTS: f32 = 256.;
/// Fewer rows for one thread cost more than they bring.
const ROWS: usize = 64;
const THREADS: usize = 4;

pub struct Far {
    painter: Painter,
    dots: f32,
    /// What this frame wants, in pixels of the screen, and what the picture shows.
    scene: Scene,
    shown: Scene,
    /// The part of the window that the bars need, and that the picture has.
    needs: Area,
    area: Area,
    pixels: Vec<u32>,
    picture: Option<Arc<RenderImage>>,
}

#[derive(Clone, Copy, PartialEq, Debug)]
struct Area {
    left: f32,
    top: f32,
    right: f32,
    bottom: f32,
}

impl Area {
    const NONE: Self = Self {
        left: f32::INFINITY,
        top: f32::INFINITY,
        right: 0.,
        bottom: 0.,
    };

    fn width(&self) -> usize {
        (self.right - self.left) as usize
    }

    fn height(&self) -> usize {
        (self.bottom - self.top) as usize
    }
}

impl Far {
    pub fn new() -> Self {
        Self {
            painter: Painter::new().expect("the painter that this program was built with"),
            dots: 1.,
            scene: Scene::default(),
            shown: Scene::default(),
            needs: Area::NONE,
            area: Area::NONE,
            pixels: Vec::new(),
            picture: None,
        }
    }

    /// `dots` is how many pixels of the screen one of the window has.
    pub fn begin(&mut self, dots: f32) {
        self.dots = dots;
        self.needs = Area::NONE;
        self.scene.lanes.clear();
        self.scene.bars.clear();
        self.scene.colors.clear();
    }

    /// Bars left of the window or above it are not for the painter.
    pub fn bar(&mut self, bar: pen::Bar) {
        let dots = self.dots;
        let (from, to, thick) = (bar.from.max(0.) * dots, bar.to * dots, bar.thick * dots);
        let top = bar.middle * dots - thick / 2.;
        if to <= from || top < 0. {
            return;
        }
        let needs = &mut self.needs;
        needs.left = needs.left.min(from.floor());
        needs.top = needs.top.min(top.floor());
        needs.right = needs.right.max(to.ceil());
        needs.bottom = needs.bottom.max((top + thick).ceil());
        let color = number(bar.color);
        let known = self.scene.colors.iter().rposition(|c| *c == color);
        let known = known.unwrap_or_else(|| {
            self.scene.colors.push(color);
            self.scene.colors.len() - 1
        });
        self.scene.lanes.push(Lane {
            first_bar: self.scene.bars.len() as u32,
            bars: 1,
            top,
            height: thick,
            ..Lane::default()
        });
        self.scene.bars.push(Bar {
            from: (from * PARTS) as u32,
            to: (to * PARTS) as u32,
            color: known as u32,
        });
    }

    /// Paints what is new and hands the picture to the window.
    pub fn end(&mut self, window: &mut Window, corner: (f32, f32)) {
        if self.scene.lanes.is_empty() {
            return;
        }
        let same = self.scene.lanes == self.shown.lanes
            && self.scene.bars == self.shown.bars
            && self.scene.colors == self.shown.colors;
        if self.picture.is_none() || !same {
            // When the painter stops itself, the last picture stays.
            if self.paint() {
                self.picture = self.hand_over();
                self.area = self.needs;
            }
            std::mem::swap(&mut self.scene, &mut self.shown);
        }
        let Some(picture) = &self.picture else {
            return;
        };
        let dots = window.scale_factor();
        let corner = point(
            px(corner.0 + self.area.left / dots),
            px(corner.1 + self.area.top / dots),
        );
        let (width, height) = (self.area.width() as f32, self.area.height() as f32);
        let area = Bounds::new(corner, size(px(width / dots), px(height / dots)));
        window
            .paint_image(area, area, Corners::default(), picture.clone(), 0, false)
            .ok();
    }

    fn paint(&mut self) -> bool {
        #[cfg(feature = "measure")]
        let _time = super::measure::Watch::start("paint");
        let needs = self.needs;
        let width = needs.width();
        // The painter only takes places from the first row of its picture on.
        for lane in &mut self.scene.lanes {
            lane.top -= needs.top;
        }
        self.pixels.resize(width * needs.height(), 0);
        let rows = needs.height().div_ceil(THREADS).max(ROWS);
        let view = View {
            from: f64::from(needs.left * PARTS),
            pixels_per_ms: f64::from(1. / PARTS),
            width: width as u32,
            stride: width as u32,
            first_row: 0,
            background: 0,
            min_tick: 0.,
            radius: 0.,
        };
        let (painter, scene) = (self.painter, &self.scene);
        let parts = self.pixels.chunks_mut(rows * width).enumerate();
        let good = std::thread::scope(|threads| {
            let parts: Vec<_> = parts
                .map(|(i, part)| {
                    let first_row = (i * rows) as u32;
                    let view = View { first_row, ..view };
                    threads.spawn(move || painter.rows(part, view, scene).is_ok())
                })
                .collect();
            parts.into_iter().all(|part| part.join().unwrap_or(false))
        });
        for lane in &mut self.scene.lanes {
            lane.top += needs.top;
        }
        good
    }

    fn hand_over(&self) -> Option<Arc<RenderImage>> {
        #[cfg(feature = "measure")]
        let _time = super::measure::Watch::start("hand over");
        let mut bytes = vec![0; self.pixels.len() * 4];
        for (to, from) in bytes.as_chunks_mut::<4>().0.iter_mut().zip(&self.pixels) {
            *to = straight(*from).to_le_bytes();
        }
        let (width, height) = (self.needs.width() as u32, self.needs.height() as u32);
        let picture = RgbaImage::from_raw(width, height, bytes)?;
        Some(Arc::new(RenderImage::new(vec![Frame::new(picture)])))
    }
}

/// The painter leaves a colour that is already faded by its alpha. The window fades it itself.
fn straight(pixel: u32) -> u32 {
    let alpha = pixel >> 24;
    if alpha == 0 || alpha == 255 {
        return pixel;
    }
    let part = |shift: u32| (((pixel >> shift & 0xFF) * 255 + alpha / 2) / alpha).min(255) << shift;
    alpha << 24 | part(16) | part(8) | part(0)
}

/// `0xAARRGGBB`, whose bytes lie in memory as the window wants them.
fn number(color: Hsla) -> u32 {
    let Rgba { r, g, b, a } = color.into();
    let byte = |part: f32| (part * 255.).round() as u32;
    byte(a) << 24 | byte(r) << 16 | byte(g) << 8 | byte(b)
}

#[cfg(test)]
mod tests {
    use gpui_kit::rgb;

    use super::*;

    fn bar(from: f32, to: f32, middle: f32, thick: f32, color: u32) -> pen::Bar {
        pen::Bar {
            from,
            to,
            middle,
            thick,
            color: rgb(color).into(),
        }
    }

    fn far() -> Far {
        let mut far = Far::new();
        far.begin(1.);
        far
    }

    /// The red part of a pixel of the window.
    fn red(far: &Far, x: usize, y: usize) -> u32 {
        let (left, top) = (far.needs.left as usize, far.needs.top as usize);
        far.pixels[(y - top) * far.needs.width() + x - left] >> 16 & 0xFF
    }

    #[test]
    fn a_thin_line_is_a_pale_one() {
        let mut far = far();
        far.bar(bar(10., 30., 5.5, 0.25, 0xFFFFFF));
        far.bar(bar(12., 30., 9.5, 1., 0xFFFFFF));
        assert!(far.paint());
        assert!((60..68).contains(&red(&far, 20, 5)), "{}", red(&far, 20, 5));
        assert_eq!(
            (red(&far, 20, 6), red(&far, 11, 9), red(&far, 12, 9)),
            (0, 0, 255)
        );
    }

    #[test]
    fn a_pale_line_keeps_its_colour() {
        let mut far = far();
        far.bar(bar(10., 30., 5.5, 0.25, 0xFFD23C));
        assert!(far.paint());
        let pixel = straight(far.pixels[10]);
        assert!((60..68).contains(&(pixel >> 24)), "{pixel:x}");
        assert!((0xF8..=0xFF).contains(&(pixel >> 16 & 0xFF)), "{pixel:x}");
        assert!((0xCC..=0xD8).contains(&(pixel >> 8 & 0xFF)), "{pixel:x}");
    }

    #[test]
    fn many_lines_in_one_pixel_add_up() {
        let mut far = far();
        for i in 0..8 {
            far.bar(bar(0., 40., 5. + (i as f32 + 0.5) / 8., 0.06, 0xFFFFFF));
        }
        assert!(far.paint());
        assert!(
            (90..130).contains(&red(&far, 20, 5)),
            "{}",
            red(&far, 20, 5)
        );
    }

    #[test]
    fn the_picture_is_as_large_as_its_bars() {
        let mut far = far();
        far.bar(bar(-9., -1., 5., 1., 0xFFFFFF));
        far.bar(bar(5., 9., -3., 1., 0xFFFFFF));
        assert_eq!(far.needs, Area::NONE);
        far.bar(bar(100.5, 140., 205., 3., 0xFFFFFF));
        far.bar(bar(90., 120., 230., 1., 0xFFFFFF));
        assert_eq!((far.needs.width(), far.needs.height()), (50, 28));
    }
}
