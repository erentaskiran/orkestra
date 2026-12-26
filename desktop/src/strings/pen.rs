//! Strokes, words and letters on the window. Sizes are in pixels of the window, already scaled.
use std::collections::HashMap;
use std::fmt::Write;
use std::sync::Arc;

use gpui_kit::{
    App, Bounds, ContentMask, FontStyle, FontWeight, Hsla, PathBuilder, Pixels, Point, ShapedLine,
    SharedString, TextAlign, TextRun, TransformationMatrix, Window, fill, font, point, px, size,
};
use ttf_parser::{Face, OutlineBuilder};

use super::caps::Places;
use super::line::Turn;
use super::look::*;

/// From the top of a row to the feet of the letters, in parts of the size of the code face.
const ASCENT: f32 = 0.965;

pub struct Pen<'a> {
    pub window: &'a mut Window,
    pub cx: &'a mut App,
    /// Where the page begins in the window.
    pub corner: (f32, f32),
    pub masks: &'a mut Masks,
    pub places: &'a mut Places,
    /// Where the line of now leaves its way in this frame.
    pub turns: &'a mut Vec<Turn>,
    pub look: Look,
    /// The factor for the sizes of `look`.
    pub scale: f32,
    /// Something is on its way, so edges may lie between two pixels.
    pub glides: bool,
}

#[derive(Clone, Copy)]
pub struct Type {
    pub family: &'static str,
    pub size: f32,
    pub weight: f32,
    pub color: Hsla,
    pub leans: bool,
}

impl Type {
    pub fn voice(size: f32, color: Hsla) -> Self {
        Self {
            family: if size >= LARGE_FROM {
                LARGE_VOICE
            } else {
                VOICE
            },
            size,
            weight: 400.,
            color,
            leans: false,
        }
    }

    pub fn code(size: f32, color: Hsla) -> Self {
        Self {
            family: CODE,
            ..Self::voice(size, color)
        }
    }

    pub fn strong(self) -> Self {
        Self {
            weight: 600.,
            ..self
        }
    }
}

/// One line of code in the picture of its work.
#[derive(Clone, Copy, Debug)]
pub struct Bar {
    pub from: f32,
    pub to: f32,
    pub middle: f32,
    pub thick: f32,
    pub color: Hsla,
}

impl Pen<'_> {
    /// A place of the page in the window.
    pub fn at(&self, x: f32, y: f32) -> Point<Pixels> {
        point(px(self.corner.0 + x), px(self.corner.1 + y))
    }

    pub fn fill(&mut self, x: f32, y: f32, width: f32, height: f32, color: Hsla) {
        let bounds = Bounds::new(self.at(x, y), size(px(width), px(height)));
        self.window.paint_quad(fill(bounds, color));
    }

    /// The middle that a stroke really gets: hairs always fill a row of pixels, and at rest the upper
    /// edge of all strokes lies between two pixels.
    pub fn on_pixels(&self, middle: f32, thick: f32) -> f32 {
        let dots = self.window.scale_factor();
        let top = ((middle - thick / 2.) * dots).round();
        match thick * dots {
            ..1. => (top + 0.5) / dots,
            _ if self.glides => middle,
            thick => (top + thick / 2.) / dots,
        }
    }

    /// A horizontal stroke with its edges at their exact places: a row of pixels that it covers in
    /// part gets a paler one.
    pub fn bar(&mut self, bar: Bar) {
        let dots = self.window.scale_factor();
        let top = (bar.middle - bar.thick / 2.) * dots;
        let bottom = top + bar.thick * dots;
        let mut paint = |from: f32, to: f32, part: f32| {
            if to > from && part > 0.04 {
                let color = bar.color.opacity(part);
                self.fill(
                    bar.from,
                    from / dots,
                    bar.to - bar.from,
                    (to - from) / dots,
                    color,
                );
            }
        };
        let (first, last) = (top.ceil(), bottom.floor());
        if first > last {
            return paint(last, first, bottom - top);
        }
        paint(first - 1., first, first - top);
        paint(first, last, 1.);
        paint(last, last + 1., bottom - last);
    }

    /// A horizontal stroke of any thickness. The window only knows whole pixels, so what is left of
    /// a pixel becomes a paler one.
    pub fn stroke(&mut self, from: f32, to: f32, middle: f32, thick: f32, color: Hsla) {
        let dots = self.window.scale_factor();
        let thick = thick * dots;
        let mut top = middle * dots - thick / 2.;
        if !self.glides || thick < 1. {
            top = top.round();
        }
        let bottom = top + thick;
        let mut paint = |y: f32, height: f32, part: f32| {
            if part > 0.04 {
                let color = if part < 0.99 {
                    color.opacity(part)
                } else {
                    color
                };
                self.fill(from, y / dots, to - from, height / dots, color);
            }
        };
        let (first, last) = (top.ceil(), bottom.floor());
        if first > last {
            return paint(last, 1., thick);
        }
        paint(first - 1., 1., first - top);
        if last > first {
            paint(first, last - first, 1.);
        }
        paint(last, 1., bottom - last);
    }

    /// Leaves gaps in the strokes of a block, at the same places in all of them: they are claims.
    /// The gaps stand on a fixed grid, so that they do not crawl when time goes on.
    pub fn gaps(&mut self, from: f32, to: f32, top: f32, height: f32) {
        let dots = self.window.scale_factor();
        let whole = |size: f32| (size * self.scale * dots).round() / dots;
        let (dash, step) = (whole(DASH), whole(DASH + DASH_GAP));
        let mut x = (from / step).floor() * step + dash;
        while x < to {
            let (left, right) = (x.max(from), (x + step - dash).min(to));
            if right > left {
                self.fill(left, top, right - left, height, self.look.ground);
            }
            x += step;
        }
    }

    pub fn cross(&mut self, x: f32, y: f32, arm: f32, color: Hsla) {
        let thick = (arm * 0.38).max(2. * self.scale);
        let mut path = PathBuilder::stroke(px(thick));
        for side in [-1., 1.] {
            path.move_to(self.at(x - arm, y - arm * side));
            path.line_to(self.at(x + arm, y + arm * side));
        }
        if let Ok(path) = path.build() {
            self.window.paint_path(path, color);
        }
    }

    pub fn clip(&mut self, x: f32, y: f32, width: f32, height: f32, draw: impl FnOnce(&mut Pen)) {
        let bounds = Bounds::new(self.at(x, y), size(px(width), px(height.max(0.))));
        let Pen {
            window,
            cx,
            corner,
            masks,
            places,
            turns,
            look,
            scale,
            glides,
        } = self;
        window.with_content_mask(Some(ContentMask { bounds }), |window| {
            draw(&mut Pen {
                window,
                cx,
                corner: *corner,
                masks,
                places,
                turns,
                look: *look,
                scale: *scale,
                glides: *glides,
            });
        });
    }

    pub fn width(&self, words: &str, kind: Type) -> f32 {
        f32::from(shape(self.window, words, kind).width())
    }

    /// Writes on `base`, cuts what is wider than `most`, and returns the width.
    pub fn words(&mut self, words: &str, x: f32, base: f32, most: f32, kind: Type) -> f32 {
        if words.is_empty() || most < kind.size || kind.color.a < 0.02 {
            return 0.;
        }
        let mut line = shape(self.window, words, kind);
        if f32::from(line.width()) > most {
            let end = line.closest_index_for_x(px(most - kind.size));
            let short = format!("{}…", words[..end].trim_end_matches([' ', '.', ',']));
            line = shape(self.window, &short, kind);
        }
        let origin = self.at(x, base - f32::from(line.ascent));
        line.paint(
            origin,
            line.ascent + line.descent,
            TextAlign::Left,
            None,
            self.window,
            self.cx,
        )
        .ok();
        f32::from(line.width())
    }

    /// Code. While its size changes every letter is a mask that the graphics card scales, and at
    /// rest it is real text, which is sharper.
    pub fn code(&mut self, text: &str, x: f32, base: f32, kind: Type, resizes: bool) {
        let kind = Type {
            weight: self.masks.nearest(kind.weight, kind.leans),
            ..kind
        };
        if !resizes || !self.masks.has_all(text) {
            // The window keeps the letters of every size for ever, so there may only be a few.
            let size = (kind.size * 2.).round() / 2.;
            self.words(text, x, base, f32::INFINITY, Type { size, ..kind });
            return;
        }
        let scale = self.window.scale_factor();
        let part = kind.size / Masks::SIZE;
        let top = base - ASCENT * kind.size;
        for (i, letter) in text.chars().enumerate().filter(|(_, c)| *c != ' ') {
            let (name, picture) = self.masks.letter(letter, kind.weight as u16, kind.leans);
            let place = self.at(x + i as f32 * kind.size * ADVANCE, top);
            let place = TransformationMatrix::unit()
                .translate(place.scale(scale))
                .scale(size(part, part));
            let area = size(px(Masks::SIZE * ADVANCE), px(Masks::HEIGHT));
            let area = Bounds::new(point(px(0.), px(0.)), area);
            self.window
                .paint_svg(area, name, Some(&picture), place, kind.color, self.cx)
                .ok();
        }
    }
}

fn shape(window: &Window, words: &str, kind: Type) -> ShapedLine {
    let mut face = font(kind.family);
    face.weight = FontWeight(kind.weight);
    if kind.leans {
        face.style = FontStyle::Italic;
    }
    let run = TextRun {
        len: words.len(),
        font: face,
        color: kind.color,
        background_color: None,
        underline: None,
        strikethrough: None,
    };
    let words = SharedString::from(words.to_owned());
    window
        .text_system()
        .shape_line(words, px(kind.size), &[run], None)
}

/// Cuts words into lines of a width, and leaves the last one longer when there are too many.
pub fn wrap(window: &Window, words: &str, kind: Type, room: f32, most: usize) -> Vec<String> {
    lines(words, most, |line| {
        f32::from(shape(window, line, kind).width()) <= room
    })
}

fn lines(words: &str, most: usize, fits: impl Fn(&str) -> bool) -> Vec<String> {
    let mut lines: Vec<String> = Vec::new();
    for word in words.split_whitespace() {
        let full = lines.len() == most;
        match lines.last_mut() {
            Some(last) if full || fits(&format!("{last} {word}")) => {
                last.push(' ');
                last.push_str(word);
            }
            _ => lines.push(word.to_owned()),
        }
    }
    lines
}

/// The name of a picture and its SVG.
type Mask = (SharedString, Arc<[u8]>);

/// The letters of the code face as small pictures. There is one for each letter and weight, however
/// long the window is open.
pub struct Masks {
    faces: HashMap<(u16, bool), Face<'static>>,
    made: HashMap<(char, u16, bool), Mask>,
}

impl Masks {
    const SIZE: f32 = 24.;
    const HEIGHT: f32 = 29.;

    pub fn new() -> Self {
        let faces = CODE_FACES.iter().map(|bytes| {
            let face = Face::parse(bytes, 0).expect("the bundled fonts load");
            ((face.weight().to_number(), face.is_italic()), face)
        });
        Self {
            faces: faces.collect(),
            made: HashMap::new(),
        }
    }

    /// The weight that there is a face for.
    fn nearest(&self, weight: f32, leans: bool) -> f32 {
        let all: &[u16] = if leans { &LEANING } else { &UPRIGHT };
        let away = |w: &&u16| (f32::from(**w) - weight).abs();
        let best = all.iter().min_by(|a, b| away(a).total_cmp(&away(b)));
        best.map_or(400., |w| f32::from(*w))
    }

    fn has_all(&self, text: &str) -> bool {
        let face = &self.faces[&(400, false)];
        let advance = |glyph| face.glyph_hor_advance(glyph) == Some((ADVANCE * 1000.) as u16);
        let has = |c| face.glyph_index(c).is_some_and(advance);
        text.is_ascii() || text.chars().all(has)
    }

    fn letter(&mut self, letter: char, weight: u16, leans: bool) -> Mask {
        let faces = &self.faces;
        let made = self.made.entry((letter, weight, leans)).or_insert_with(|| {
            let face = &faces[&(weight, leans)];
            let mut outline = Outline(String::new());
            if let Some(glyph) = face.glyph_index(letter) {
                face.outline_glyph(glyph, &mut outline);
            }
            let (width, height) = (Self::SIZE * ADVANCE, Self::HEIGHT);
            let units = (width * 1000. / Self::SIZE, height * 1000. / Self::SIZE);
            let picture = format!(
                "<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' \
                 viewBox='0 0 {} {}'><path d='{}'/></svg>",
                units.0, units.1, outline.0
            );
            let slope = if leans { "i" } else { "" };
            let name = format!("letter-{weight}{slope}-{}", letter as u32);
            (name.into(), picture.into_bytes().into())
        });
        made.clone()
    }
}

/// The path of a letter, from the line of its feet to the top of its picture.
struct Outline(String);

impl Outline {
    fn add(&mut self, command: char, points: &[(f32, f32)]) {
        self.0.push(command);
        for (x, y) in points {
            write!(self.0, "{x} {} ", ASCENT * 1000. - y).expect("a string takes all");
        }
    }
}

impl OutlineBuilder for Outline {
    fn move_to(&mut self, x: f32, y: f32) {
        self.add('M', &[(x, y)]);
    }

    fn line_to(&mut self, x: f32, y: f32) {
        self.add('L', &[(x, y)]);
    }

    fn quad_to(&mut self, x1: f32, y1: f32, x: f32, y: f32) {
        self.add('Q', &[(x1, y1), (x, y)]);
    }

    fn curve_to(&mut self, x1: f32, y1: f32, x2: f32, y2: f32, x: f32, y: f32) {
        self.add('C', &[(x1, y1), (x2, y2), (x, y)]);
    }

    fn close(&mut self) {
        self.0.push('Z');
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn there_is_a_face_for_every_weight_and_all_have_one_width() {
        let masks = Masks::new();
        assert_eq!(masks.faces.len(), UPRIGHT.len() + LEANING.len());
        for face in masks.faces.values() {
            for letter in "iWm0_ğş".chars() {
                let glyph = face.glyph_index(letter).unwrap();
                assert_eq!(face.glyph_hor_advance(glyph), Some(500), "{letter}");
            }
        }
    }

    #[test]
    fn a_line_with_other_letters_is_left_to_the_text_of_the_window() {
        let masks = Masks::new();
        assert!(masks.has_all("ağaç = 1"));
        assert!(!masks.has_all("a → b") && !masks.has_all("漢"));
    }

    #[test]
    fn words_are_cut_into_lines_between_them() {
        let fits = |line: &str| line.len() <= 9;
        assert_eq!(lines("a loop may start", 3, fits), ["a loop", "may start"]);
        assert_eq!(
            lines("a loop may start late", 2, fits),
            ["a loop", "may start late"]
        );
        assert_eq!(lines("", 2, fits), Vec::<String>::new());
    }

    #[test]
    fn a_letter_is_made_once() {
        let mut masks = Masks::new();
        let first = masks.letter('g', 600, false);
        let again = masks.letter('g', 600, false);
        assert!(Arc::ptr_eq(&first.1, &again.1));
        assert!(String::from_utf8_lossy(&first.1).contains("<path d='M"));
        assert_ne!(masks.letter('g', 400, true).0, first.0);
    }

    #[test]
    fn weights_between_two_faces_take_the_nearer_one() {
        let masks = Masks::new();
        assert_eq!(masks.nearest(870., false), 900.);
        assert_eq!(masks.nearest(870., true), 400.);
    }
}
