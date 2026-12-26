//! Everything that a designer may want to change: colours, type, sizes, times and springs. Sizes are
//! for a window of 1920x1080 and grow with it.
use gpui_kit::{Hsla, rgb};

pub const CODE: &str = "Iosevka Curly Slab";
pub const VOICE: &str = "Literata";
/// The same face, cut for large words and set closer.
pub const LARGE_VOICE: &str = "Literata Display";
pub const LARGE_FROM: f32 = 26.;

pub const CODE_FACES: [&[u8]; 7] = [
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-Regular.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-RegularItalic.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-Medium.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-SemiBold.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-Bold.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-ExtraBold.ttf"),
    include_bytes!("../../assets/fonts/IosevkaCurlySlab-Heavy.ttf"),
];

pub const VOICE_FACES: [&[u8]; 4] = [
    include_bytes!("../../assets/fonts/Literata-Regular.ttf"),
    include_bytes!("../../assets/fonts/Literata-SemiBold.ttf"),
    include_bytes!("../../assets/fonts/LiterataDisplay-Regular.ttf"),
    include_bytes!("../../assets/fonts/LiterataDisplay-SemiBold.ttf"),
];

/// The weights of `CODE_FACES`, upright and leaning.
pub const UPRIGHT: [u16; 6] = [400, 500, 600, 700, 800, 900];
pub const LEANING: [u16; 1] = [400];

/// Width of every letter of the code face, and where it stands in its row, in parts of its size.
pub const ADVANCE: f32 = 0.5;
pub const MIDDLE: f32 = 0.34;

#[derive(Clone, Copy)]
pub struct Look {
    pub ground: Hsla,
    /// A string, by its proof.
    pub string: [Hsla; 5],
    /// The same in the river, where strings lie side by side.
    pub river: [Hsla; 5],
    /// How much of the first of them a way far behind the rows has.
    pub quiet: f32,
    /// A line of code, by its proof.
    pub code: [Hsla; 5],
    pub ink: Hsla,
    pub mid: Hsla,
    pub dim: Hsla,
    /// Thin rules, and a string that has no line yet.
    pub rule: Hsla,
    /// Just now.
    pub hot: Hsla,
    pub red: Hsla,
    /// The one bright field: you.
    pub paper: Hsla,
    pub on_paper: Hsla,
    pub on_paper_mid: Hsla,
    pub on_paper_dim: Hsla,
    pub on_paper_red: Hsla,
    /// Thin rules on it.
    pub on_paper_rule: Hsla,
    /// Letters can not have the colour of just now on this ground, so a band of it lies behind them.
    pub hot_behind: bool,
}

fn c(hex: u32) -> Hsla {
    rgb(hex).into()
}

impl Look {
    pub fn of(dark: bool) -> Self {
        if dark { Self::dark() } else { Self::light() }
    }

    fn dark() -> Self {
        Self {
            ground: c(0x0D1012),
            string: [0x56625F, 0x6F7A77, 0x9AA5A1, 0xCFD8D5, 0xCFD8D5].map(c),
            river: [0x3B4A45, 0x5F6C68, 0x97A39F, 0xD6DFDC, 0xD6DFDC].map(c),
            quiet: 0.42,
            code: [0xB4BEBA, 0xBFC8C5, 0xDDE3E0, 0xE6EBE9, 0xEFF3F1].map(c),
            ink: c(0xE6EBE9),
            mid: c(0xAAB4B1),
            dim: c(0x87928F),
            rule: c(0x2A3134),
            hot: c(0xFFD23C),
            red: c(0xFF6A4A),
            paper: c(0xE8EEEC),
            on_paper: c(0x0D1012),
            on_paper_mid: c(0x414B4A),
            on_paper_dim: c(0x566160),
            on_paper_red: c(0xB3260C),
            on_paper_rule: c(0xB9C3C0),
            hot_behind: false,
        }
    }

    fn light() -> Self {
        Self {
            ground: c(0xE9EDEB),
            string: [0xB3BCB9, 0x8B9693, 0x5F6A67, 0x29322F, 0x29322F].map(c),
            river: [0xC0CAC6, 0x93A09B, 0x5F6D68, 0x1F2826, 0x1F2826].map(c),
            quiet: 0.5,
            code: [0x47514F, 0x3B4543, 0x1D2422, 0x141A18, 0x0A0E0D].map(c),
            ink: c(0x141A18),
            mid: c(0x414B49),
            dim: c(0x566260),
            rule: c(0xC6CECB),
            hot: c(0xF5BF1E),
            red: c(0xC02A0E),
            paper: c(0x11181A),
            on_paper: c(0xEEF3F1),
            on_paper_mid: c(0xB9C3C0),
            on_paper_dim: c(0x94A09D),
            on_paper_red: c(0xFF7A5C),
            on_paper_rule: c(0x475250),
            hot_behind: true,
        }
    }
}

/// Weight of the letters, by proof. Those of a claim lean.
pub const WEIGHT: [f32; 5] = [400., 400., 600., 700., 900.];
/// Thickness of a string in parts of its row. That of a claim is dashed: drawn, then left out.
pub const THICK: [f32; 5] = [0.3, 0.46, 0.7, 0.94, 0.94];
pub const HAIR: f32 = 0.8;
pub const DASH: f32 = 5.;
pub const DASH_GAP: f32 = 3.4;

/// A string takes no more height than this, also where its row is higher.
pub const ROW_OF_STRING: f32 = 10.;
/// From one line of a paragraph to the next, in parts of the size of its letters.
pub const PARAGRAPH_ROW: f32 = 1.42;

/// Below the first height one string stands for as many neighbours as fill the second, and it never
/// takes in another file or lines that were born so many seconds apart, once it has the third.
pub const GROUP_BELOW: f32 = 2.5;
pub const GROUP_BELOW_SLOW: f32 = 4.;
pub const ROW_OF_GROUP: f32 = 4.;
pub const GROUP: f32 = 2.9;
/// While they tremble, and while more than two works do, strings are fewer and thicker.
pub const GROUP_THAT_TREMBLES: f32 = 4.2;
pub const GROUP_OF_MANY: f32 = 6.;
pub const GROUP_LEAST: f32 = 1.4;
pub const GROUP_TIME: f64 = 240.;

/// The river. The strings of a row are together as high as the lines that lived then, in parts of those
/// that live now, bent by a power, and never lower than this.
pub const BODY_BEND: f32 = 0.62;
pub const BODY_LEAST: f32 = 32.;
/// A string opens so far right of its birth and closes so far right of its end.
pub const OPENS: f32 = 44.;
pub const CLOSES: f32 = 31.;
pub const STRINGS_OF_ROW: usize = 24;
pub const STRING_LEAST: f32 = 5.;
pub const STRING_USUAL: f32 = 5.4;
/// So far before the line the lines beside the letters begin to get the height of these, and have it.
pub const HAND_FROM: f32 = 300.;
pub const HAND_TO: f32 = 70.;
/// The same for the lens of a page. Before it the body has only a part of the height.
pub const LENS_FROM: f32 = 520.;
pub const LENS_TO: f32 = 50.;
pub const BEFORE_LENS: f32 = 0.62;
/// Thickness of a string of a row in parts of its height, by proof. That of a claim is dashed.
pub const THICK_IN_ROW: [f32; 5] = [0.8, 0.72, 0.84, 0.9, 0.92];
pub const DASH_IN_ROW: f32 = 9.;
pub const DASH_GAP_IN_ROW: f32 = 4.;
/// What was just written is yellow from its birth on, and at least so far before the line.
pub const HOT_LEAST: f32 = 26.;
/// The body stands on a piece of ground that is a little larger.
pub const AROUND_BODY: f32 = 3.;

/// The ways from `main` to a row and back: so many strings, how thick, and how far apart.
pub const WAY_STRINGS: usize = 9;
pub const WAY_THICK: f32 = 2.6;
pub const WAY_APART: f32 = 3.7;
/// Half of the width of all of them.
pub const WAY_HALF: f32 = 16.1;
/// The widest curve of a way, and of one that crosses other rows. That one falls as a quiet shape.
pub const WAY_CURVE: f32 = 260.;
pub const WAY_CURVE_FAR: f32 = 64.;
pub const WAY_TURN_LEAST: f32 = 34.;
/// A way back lands so far right of its merge: from the lowest row, and from any other.
pub const LANDS: f32 = 150.;
pub const LANDS_FAR: f32 = 64.;
/// The body of a merged work runs together over its last part: at most so long and never shorter than
/// that. A short white part still gives it so much.
pub const FUNNEL_LONG: f32 = 80.;
pub const FUNNEL_LEAST: f32 = 6.;
pub const FUNNEL_WHITE: f32 = 24.;
/// The least room between the end of a body and its landing, in which it bends down.
pub const WAY_BEND: f32 = 18.;
/// How a work that ended without a merge is torn: where each string stops, and how its end hangs.
pub const TORN_FROM: f32 = 12.;
pub const TORN_STEP: f32 = 9.;
pub const TORN_THICK: f32 = 2.4;
pub const TORN_DEEP: f32 = 0.16;
/// Seconds in which a new way grows, and in which it stands before all others.
pub const WAY_GROWS: f64 = 0.9;
pub const WAY_IN_FRONT: f64 = 3.2;
/// The widest row of a string that is not opened.
pub const LOOSE_ROW: f32 = 3.6;
pub const LOOSE_ROW_OF_ONE: f32 = 7.;
/// A blank line, and a line that is gone, in parts of a row.
pub const BLANK_ROW: f32 = 0.5;
pub const DEAD_ROW: f32 = 0.22;

/// Below the first height a line of code is nothing, then a bar. Letters come between the last two.
/// They have one size, so that none are too small to be read.
pub const BARS_FROM: f32 = 5.;
pub const LETTERS_FROM: f32 = 13.;
pub const LETTERS_FULL: f32 = 18.;
pub const LETTER_IN_ROW: f32 = 0.66;
pub const LETTER_LEAST: f32 = 11.5;
pub const LETTER_MOST: f32 = 17.;
/// Over how many lines a full row becomes a hair, above the opened ones and below them.
pub const LENS_ABOVE: f32 = 1.6;
pub const LENS_BELOW: f32 = 4.;

/// A size of words. Small ones do not shrink as far as the window does.
pub fn text(size: f32, scale: f32) -> f32 {
    (size * scale).max(if size >= 15. { 13. } else { 12. })
}

/// 1 for what has just happened, 0 for what is old.
pub fn heat(age: f64, until: f64, ends: f64) -> f32 {
    ((ends - age) / (ends - until)).clamp(0., 1.) as f32
}

/// The place of the line in parts of the window.
pub const LINE: f32 = 0.54;
pub const LINE_WITH_QUESTION: f32 = 0.42;
pub const LINE_OF_ONE: f32 = 0.38;
pub const LINE_OF_FINISHED: f32 = 0.4;
pub const LINE_OF_DAY: f32 = 0.62;
pub const LINE_OF_WEEKS: f32 = 0.68;
pub const LINE_OF_PAGE: f32 = 0.36;
pub const LINE_OF_DAY_WITH_QUESTION: f32 = 0.56;
pub const LINE_OF_FIND: f32 = 0.44;
/// So far the line gives way when nothing new is to start.
pub const SHUT: f32 = 18.;

pub const MARGIN: f32 = 40.;
pub const TOP: f32 = 118.;
pub const ABOVE_ROWS: f32 = 26.;
pub const BOTTOM: f32 = 78.;
/// From the line to the words.
pub const GUTTER: f32 = 34.;
/// Heights of rows: all others, those below the opened work, the chosen one among low ones, a question
/// that waits, and a work that is alone. The least ones are in pixels: no word is smaller.
pub const THIN: f32 = 148.;
pub const THIN_BY_ONE: f32 = 24.;
pub const ROW_CHOSEN: f32 = 134.;
pub const ROW_LOWEST: f32 = 17.;
pub const ROW_LEAST: f32 = 18.;
pub const STRIP: f32 = 58.;
pub const STRIP_LEAST: f32 = 47.;
pub const OPEN_ALONE: f32 = 800.;
/// The most that an open question takes of the height: alone, above many rows, in an opened work and in
/// the day.
pub const PAPER: f32 = 0.74;
/// The paper of a trouble, and the least that its words need in a small window.
pub const TROUBLE: f32 = 262.;
pub const TROUBLE_LEAST: f32 = 190.;
/// The words under the field for new work, above the rows.
pub const NEW_WORK: f32 = 136.;
pub const PAPER_OF_MANY: f32 = 0.6;
pub const PAPER_OF_ONE: f32 = 0.5;
/// In an opened work, when the words of the question need more.
pub const WORDS_OF_ONE: f32 = 0.64;
pub const PAPER_OF_DAY: f32 = 0.72;
/// A row of code in the opened work, in the chosen and in a merged one.
pub const ROW_OPEN: f32 = 23.;
pub const ROW_OF_ONE: f32 = 24.;
pub const ROW_OF_FINISHED: f32 = 26.;
/// The most lines of code that a row shows under its words, their size, how high the string of each is,
/// and how high the block of all others.
pub const LINES_OF_ROW: usize = 3;
pub const CODE_OF_ROW: f32 = 14.;
pub const STRING_OF_ROW: f32 = 8.;
pub const BLOCK: f32 = 56.;
/// Lower rows are not all of one height: the chosen one is higher.
pub const LOW_ROW: f32 = 84.;
/// Between the strings of two rows.
pub const ROW_GAP: f32 = 22.;
/// Opened rows at each side of the hand in a merged work, and the fewest and the most in the others.
pub const AROUND_FINISHED: f32 = 5.5;
pub const AROUND_LEAST: f32 = 1.5;
pub const AROUND_MOST: f32 = 16.;
/// The column of the titles in rows of one line, in parts of the room: as wide as the longest title,
/// within these limits.
pub const TITLES: [f32; 2] = [0.4, 0.72];
/// Room for the short state and the time beside the title, in sizes of the letters.
pub const STATE_AND_TIME: f32 = 15.5;
/// Height of the words above the code until they are drawn once, and the size of the title.
pub const HEAD_BEFORE_ANY: f32 = 150.;
pub const TITLE: f32 = 19.;
pub const TITLE_OF_ONE: f32 = 28.;
/// So many times longer than usual is far too slow.
pub const VERY_SLOW: f64 = 4.;
/// Lower rows have no words.
pub const WORDS_FROM: f32 = 9.;
/// Rows from this height on say when their work began, if that is out of sight.
pub const SINCE_FROM: f32 = 88.;
/// Pictures of merged works: on the ground, and in the day.
pub const GROUND_HEIGHT: f32 = 46.;
pub const DAY_ROW: f32 = 3.;
pub const DAY_HEIGHT: f32 = 590.;
pub const DAY_GAP: f32 = 16.;
/// Of more than so many each is one bar, so high for each of its lines.
pub const MANY_OF_DAY: usize = 40;
pub const DAY_BAR: f32 = 0.55;
/// The ground gets thicker with each work of the day.
pub const GROUND: f32 = 9.;
pub const GROUND_FOR_FIRST: f32 = 1.;
pub const GROUND_MOST: f32 = 22.;
/// From the lower end of the rows to it, and to the pictures on it.
pub const GROUND_AT: f32 = 54.;
pub const PICTURES_AT: f32 = 6.;

/// Speed of the critically damped springs, 1 / s. After 5.8 / speed 98 % of the way is done.
pub const SPRING: f32 = 11.;
pub const SPRING_LINE: f32 = 9.;
/// The line goes round what it lets in, and a paper goes when it has not closed onto something.
pub const SPRING_LET_IN: f32 = 18.;
pub const SPRING_PAPER_GOES: f32 = 14.;
pub const SPRING_MONEY: f32 = 16.;
pub const SPRING_BRAKE: f32 = 12.;
pub const SPRING_LIFT: f32 = 12.;
pub const SPRING_LENS: f32 = 7.;
pub const SPRING_SCALE: f32 = 8.;
pub const SPRING_JUMP: f32 = 9.;
pub const SPRING_MERGE: f32 = 5.5;
pub const SPRING_GROUND: f32 = 30.;
pub const SPRING_MASS: f32 = 6.;
pub const SPRING_DAY: f32 = 8.;
pub const SPRING_AFTER_STOP: f32 = 5.;
/// Lines go to `main` one after the other: so far the last one is behind the first.
pub const MERGE_ROW: f32 = 0.6;

/// Words are silent while their row moves: from the first speed on they fade, at the second they are
/// gone. In pixels for a second.
pub const SILENT_FROM: f32 = 90.;
pub const SILENT: f32 = 280.;

/// "Just now", in seconds of the work: a line has its colour until the first and loses it until the
/// second. So has the picture of a merged work. The string is thicker by a part.
pub const HOT: f64 = 90.;
pub const HOT_ENDS: f64 = 120.;
pub const HOT_MERGED: f64 = 90.;
pub const HOT_MERGED_ENDS: f64 = 150.;
pub const HOT_THICKER: f32 = 0.9;
/// Letters are yellow for a shorter time, and never after an edit of more lines.
pub const HOT_LETTERS: f64 = 20.;
pub const HOT_LETTERS_END: f64 = 40.;
pub const HOT_LETTERS_MOST: usize = 12;
/// Seconds in which a new line opens its place.
pub const GROW: f64 = 0.28;
/// A gain of weight runs from the middle to both sides, overshoots and rests.
pub const GAIN: f64 = 0.52;
pub const GAIN_ROW: f64 = 0.026;
pub const GAIN_OVER: f32 = 220.;
/// Room under a failing test for how many more fail.
pub const NOTE: f32 = 32.;
/// The stroke of the reviewer.
pub const STRIKE: f64 = 0.55;

/// While a test runs, the strings of its work tremble: so far from the line, and with these steps of
/// the wave over pixels and seconds. They are held at the line itself.
pub const TREMBLE_FAR: f32 = 160.;
pub const TREMBLE_WAVE: f32 = 17.;
pub const TREMBLE_BEATS: f32 = 34.;
/// How high they tremble so many seconds after the test began, in pixels.
pub fn tremble(age: f32) -> f32 {
    (0.75 + 0.4 * (-age / 12.).exp()) * (1. + 1.4 * (-age / 1.6).exp())
}
/// When all tests have passed, one pull runs from the line to the left edge: seconds, how high, and
/// how wide its bell is.
pub const PLUCK: f64 = 0.75;
pub const PLUCK_HIGH: f32 = 6.;
pub const PLUCK_WIDE: f32 = 46.;
/// Seconds in which the strings of a failing test let go of the line, how far they end before it, and
/// how much of them hangs.
pub const SNAP: f64 = 0.55;
pub const SNAP_BACK: f32 = 24.;
pub const SNAP_HANGS: f32 = 80.;
/// The stroke at the end of a work that failed at GitHub: so far before the line at least, and so
/// much of the height of the work.
pub const END_BEFORE: f32 = 12.;
pub const END_DEEP: f32 = 0.62;
/// The strings of a piece that is taken away end so far before the line.
pub const LIFTED: f32 = 90.;
/// How fast the trembling begins and ends, 1 / s.
pub const SPRING_TREMBLE: f32 = 5.;

/// How far back the window looks: so many times the age of the oldest work, within limits. The last
/// number of each is the bend: from this part of it on time gets denser.
pub const DEPTH: f64 = 1.05;
pub const DEPTH_LEAST: f64 = 40. * 60.;
pub const DEPTH_MOST: f64 = 2.6 * 3600.;
pub const BEND: f64 = 1. / 9.;
pub const DEPTH_OF_ONE: f64 = 1.06;
pub const BEND_OF_ONE: f64 = 1. / 16.;
pub const DEPTH_OF_FINISHED: f64 = 1.03;
/// So much of it that the scale is straight.
pub const STRAIGHT: f64 = 1e3;
/// Find looks back over two days, and the last hour of them runs evenly.
pub const DEPTH_OF_FIND: f64 = 1.8 * 86400.;
pub const BEND_OF_FIND: f64 = 3600.;
/// The depths that a hand can choose: 8 hours and one edit.
pub const DEEPEST: f64 = 8. * 3600.;
pub const NEAREST: f64 = 6.;
/// Time in which nothing worked: longer than the first is drawn as short as the second.
pub const IDLE: f64 = 600.;
pub const FOLDED: f64 = 90.;
/// Merged works stay on the ground for so long.
pub const DAY: f64 = 8. * 3600.;
/// Seconds for one step of the wheel, and how many times faster the past is played.
pub const WHEEL: f64 = 30.;
pub const REPLAY: f64 = 12.;
/// Seconds in which an act can be taken back. Only then is it sent.
pub const HOLD: f64 = 8.;
/// The most steps of money that one answer gives.
pub const STEPS_OF_MONEY: u32 = 5;
