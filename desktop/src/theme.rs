use gpui_kit::component::{Theme, ThemeMode};
use gpui_kit::{App, Div, FontFeatures, FontWeight, Hsla, Styled, div, px, rgb};
use std::borrow::Cow;
use std::sync::Arc;

use crate::model::Kind;

pub const TEXT: &str = "Atkinson Hyperlegible Next";
pub const MONO: &str = "Atkinson Hyperlegible Mono";

pub const SMALL: f32 = 11.;
pub const BASE: f32 = 13.;
pub const READ: f32 = 15.;
pub const TITLE: f32 = 21.;

/// The left column. The score uses the same width for its names, so one line runs down the window.
pub const LIST_W: f32 = 288.;
pub const BAR_H: f32 = 40.;
pub const STATUS_H: f32 = 26.;

#[derive(Clone, Copy)]
pub struct Palette {
    pub ground: Hsla,
    pub side: Hsla,
    pub selected: Hsla,
    pub hover: Hsla,
    pub line: Hsla,
    pub ink: Hsla,
    pub ink2: Hsla,
    pub ink3: Hsla,
    pub you: Hsla,
    pub on_you: Hsla,
    pub fail: Hsla,
    plan: Hsla,
    build: Hsla,
    check: Hsla,
    review: Hsla,
    merge: Hsla,
}

fn c(hex: u32) -> Hsla {
    rgb(hex).into()
}

impl Palette {
    pub fn dark() -> Self {
        Self {
            ground: c(0x20211F),
            side: c(0x1A1B19),
            selected: c(0x343630),
            hover: c(0x262824),
            line: c(0x343631),
            ink: c(0xECEBE4),
            ink2: c(0xB4B5AC),
            ink3: c(0x9FA197),
            you: c(0x8FAEFF),
            on_you: c(0x0E1530),
            fail: c(0xFF8573),
            plan: c(0x4C5247),
            build: c(0xB4B9AA),
            check: c(0x8D9385),
            review: c(0x7E8576),
            merge: c(0xD6D8CC),
        }
    }

    pub fn light() -> Self {
        Self {
            ground: c(0xFBFBF9),
            side: c(0xF0F1EC),
            selected: c(0xDADDD2),
            hover: c(0xE7E9E1),
            line: c(0xD6D9CE),
            ink: c(0x1C1E1A),
            ink2: c(0x4C4F47),
            ink3: c(0x5A5D54),
            you: c(0x2443CF),
            on_you: c(0xFFFFFF),
            fail: c(0xB0241B),
            plan: c(0xCACDC1),
            build: c(0x50554A),
            check: c(0x7F8475),
            review: c(0x8F9584),
            merge: c(0x2E312B),
        }
    }

    pub fn of(dark: bool) -> Self {
        if dark { Self::dark() } else { Self::light() }
    }

    pub fn stage(&self, kind: Kind) -> Hsla {
        match kind {
            Kind::Plan => self.plan,
            Kind::Build => self.build,
            Kind::Check => self.check,
            Kind::Review => self.review,
            Kind::Merge => self.merge,
            Kind::You => self.you,
            _ => self.ink3,
        }
    }

    /// The colour for a word set on a stage block.
    pub fn on_stage(&self, kind: Kind) -> Hsla {
        let light = self.ground.l > 0.5;
        match kind {
            Kind::Build => self.ground,
            Kind::Review if !light => self.on_you,
            _ => self.ink,
        }
    }
}

pub fn load_fonts(cx: &App) {
    let fonts: [&'static [u8]; 5] = [
        include_bytes!("../assets/fonts/AtkinsonHyperlegibleNext-Regular.ttf"),
        include_bytes!("../assets/fonts/AtkinsonHyperlegibleNext-Medium.ttf"),
        include_bytes!("../assets/fonts/AtkinsonHyperlegibleNext-SemiBold.ttf"),
        include_bytes!("../assets/fonts/AtkinsonHyperlegibleMono-Regular.ttf"),
        include_bytes!("../assets/fonts/AtkinsonHyperlegibleMono-Medium.ttf"),
    ];
    cx.text_system()
        .add_fonts(fonts.into_iter().map(Cow::Borrowed).collect())
        .expect("the bundled fonts load");
}

/// Gives the borrowed text input our colours and type.
pub fn dress_inputs(dark: bool, cx: &mut App) {
    let mode = if dark {
        ThemeMode::Dark
    } else {
        ThemeMode::Light
    };
    Theme::change(mode, None, cx);
    let p = Palette::of(dark);
    Theme::update(cx, |t| {
        t.font_family = TEXT.into();
        t.mono_font_family = MONO.into();
        t.colors.foreground = p.ink;
        t.colors.muted_foreground = p.ink3;
        t.colors.background = p.ground;
        t.colors.caret = p.ink;
        t.colors.selection = p.ink.opacity(0.22);
        t.colors.ring = p.ink3;
        t.colors.window_border = p.line;
        t.window_radius = px(10.);
    });
}

pub fn tabular() -> FontFeatures {
    FontFeatures(Arc::new(vec![("tnum".into(), 1)]))
}

pub fn mono(size: f32) -> Div {
    div().font_family(MONO).text_size(px(size))
}

pub fn text(size: f32) -> Div {
    div().text_size(px(size))
}

/// Times, lengths and money: the text face with figures of equal width.
pub fn figure(size: f32) -> Div {
    text(size).flex_none().whitespace_nowrap()
}

pub fn strong(size: f32) -> Div {
    text(size).font_weight(FontWeight::MEDIUM)
}
