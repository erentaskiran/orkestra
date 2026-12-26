//! The window of ork. Every line
//! of code is a string: it begins when an agent writes it, it gets heavier with everything that it
//! survives, and at the line of NOW it opens into letters of the same weight.
mod ask;
mod axis;
mod band;
mod body;
mod brake;
mod caps;
mod change;
mod change_page;
mod client;
mod clock;
mod day;
mod diff;
mod ended;
mod event;
mod far;
mod feed;
mod find;
mod find_page;
mod folders;
mod frame;
mod hand;
mod keys;
mod lens;
mod line;
mod live;
mod look;
#[cfg(feature = "measure")]
mod measure;
mod model;
mod motion;
mod new_work;
mod notes;
mod outbox;
mod paint;
mod past;
mod pen;
mod places;
mod question;
mod records;
mod river;
mod row;
mod say;
mod silence;
mod source;
mod space;
mod start;
mod start_page;
mod strokes;
mod told;
mod trouble;
mod view;
mod watch;
mod weeks;
mod words;

use std::borrow::Cow;

use gpui_kit::App;

pub use ask::AskId;
#[cfg(test)]
pub use new_work::Stage;
pub use new_work::Unsent;
pub use view::Strings;

pub fn load_fonts(cx: &App) {
    let fonts = look::CODE_FACES.iter().chain(&look::VOICE_FACES);
    cx.text_system()
        .add_fonts(fonts.map(|f| Cow::Borrowed(*f)).collect())
        .expect("the bundled fonts load");
}
