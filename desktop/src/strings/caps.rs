//! The keys that are drawn, and the places that the mouse can press. A drawn key does by mouse what it
//! does by hand, wherever it stands.
use gpui_kit::Hsla;

use super::hand::Pick;
use super::keys::Key;
use super::look::*;
use super::pen::{Pen, Type};

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Click {
    Key(Key),
    /// Puts the hand on it. A second click goes in.
    Pick(Pick),
    Open(u32),
    Found(usize),
    /// So many days before today.
    DayBack(usize),
    /// Starts the live view again.
    Retry,
    /// The page of ork itself.
    Ork,
    /// A part of the page of ork, by its place.
    Part(usize),
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Place {
    pub left: f32,
    pub top: f32,
    pub width: f32,
    pub height: f32,
    pub click: Click,
}

/// All places of a frame. Of two that cover each other the later one takes the click.
#[derive(Default)]
pub struct Places(Vec<Place>);

impl Places {
    pub fn add(&mut self, left: f32, top: f32, width: f32, height: f32, click: Click) {
        self.0.push(Place {
            left,
            top,
            width,
            height,
            click,
        });
    }

    pub fn clear(&mut self) {
        self.0.clear();
    }

    pub fn at(&self, x: f32, y: f32) -> Option<Click> {
        let covers = |p: &&Place| {
            (p.left..p.left + p.width).contains(&x) && (p.top..p.top + p.height).contains(&y)
        };
        self.0.iter().rfind(covers).map(|p| p.click)
    }

    #[cfg(any(test, feature = "measure"))]
    pub fn of(&self, key: Key) -> Option<(f32, f32)> {
        self.middle(Click::Key(key))
    }

    #[cfg(any(test, feature = "measure"))]
    pub fn middle(&self, click: Click) -> Option<(f32, f32)> {
        let place = self.0.iter().rfind(|p| p.click == click)?;
        Some((place.left + place.width / 2., place.top + place.height / 2.))
    }
}

/// The two colours of a cap: the key, and what it does.
#[derive(Clone, Copy)]
pub struct CapInks {
    pub key: Hsla,
    pub words: Hsla,
}

impl Pen<'_> {
    /// Widths of the box and of the words after it.
    fn cap_width(&self, sign: &str, words: &str) -> (f32, f32) {
        let k = self.scale;
        let size = text(15., k);
        let ink = self.look.ink;
        let sign = self.width(sign, Type::code(text(13., k), ink).strong());
        let wide = match words {
            "" => 0.,
            _ => self.width(words, Type::voice(size, ink)) + 9. * k,
        };
        ((sign + size * 0.9).max(size * 1.6), wide)
    }

    pub fn width_of_cap(&self, key: Key, words: &str) -> f32 {
        let (sign, after) = self.cap_width(key.sign(), words);
        sign + after
    }

    /// One key with what it does, and returns where the next one can stand.
    pub fn cap(&mut self, key: Key, words: &str, x: f32, base: f32, inks: CapInks) -> f32 {
        self.cap_of((key.sign(), Click::Key(key)), words, x, base, inks)
    }

    /// The same for keys that no `Key` stands for.
    pub fn cap_of(
        &mut self,
        (sign, click): (&str, Click),
        words: &str,
        x: f32,
        base: f32,
        inks: CapInks,
    ) -> f32 {
        let k = self.scale;
        let size = text(15., k);
        let (wide, after) = self.cap_width(sign, words);
        let (top, height) = ((base - size * 1.12).round(), (size * 1.55).round());
        self.outline(x.round(), top, wide.round(), height, inks.key);
        let kind = Type::code(text(13., k), inks.key).strong();
        let left = x + (wide - self.width(sign, kind)) / 2.;
        self.words(sign, left, base, f32::INFINITY, kind);
        let kind = Type::voice(size, inks.words);
        self.words(words, x + wide + 9. * k, base, f32::INFINITY, kind);
        if inks.key.a > 0.5 {
            let (left, wide) = (x - 5. * k, wide + after + 12. * k);
            let (top, high) = (base - size * 1.7, size * 2.6);
            self.places.add(left, top, wide, high, click);
        }
        x + wide + after + if words.is_empty() { 14. } else { 30. } * k
    }

    /// Keys beside each other, in as many lines as they need. Returns the end of the last one.
    pub fn caps(
        &mut self,
        keys: &[(Key, &str)],
        x: f32,
        base: f32,
        right: f32,
        inks: CapInks,
    ) -> (f32, f32) {
        let (mut next, mut base) = (x, base);
        for (key, words) in keys {
            let (wide, after) = self.cap_width(key.sign(), words);
            if next > x && next + wide + after > right {
                next = x;
                base += text(15., self.scale) * 2.3;
            }
            next = self.cap(*key, words, next, base, inks);
        }
        (next, base)
    }

    pub fn outline(&mut self, x: f32, y: f32, width: f32, height: f32, color: Hsla) {
        let thin = 1.;
        self.fill(x, y, width, thin, color);
        self.fill(x, y + height - thin, width, thin, color);
        self.fill(x, y + thin, thin, height - 2. * thin, color);
        self.fill(x + width - thin, y + thin, thin, height - 2. * thin, color);
    }

    /// Words in several lines. Returns the base of the line after them.
    pub fn paragraph(
        &mut self,
        words: &str,
        x: f32,
        base: f32,
        room: f32,
        most: usize,
        kind: Type,
    ) -> f32 {
        let row = kind.size * PARAGRAPH_ROW;
        let lines = super::pen::wrap(self.window, words, kind, room, most);
        for (i, line) in lines.iter().enumerate() {
            self.words(line, x, base + i as f32 * row, room, kind);
        }
        base + lines.len() as f32 * row
    }

    /// Words that end at `right`. Returns where they begin.
    pub fn words_to(&mut self, words: &str, right: f32, base: f32, kind: Type) -> f32 {
        let x = right - self.width(words, kind);
        self.words(words, x, base, f32::INFINITY, kind);
        x
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_last_place_lies_on_top() {
        let mut places = Places::default();
        places.add(0., 0., 100., 100., Click::Open(1));
        places.add(10., 10., 20., 20., Click::Key(Key::Enter));
        assert_eq!(places.at(15., 15.), Some(Click::Key(Key::Enter)));
        assert_eq!(places.at(50., 50.), Some(Click::Open(1)));
        assert_eq!(places.at(150., 50.), None);
    }
}
