mod calm;
mod format;
mod guide;
mod keep;
mod lack;
mod machine;
mod making;
mod model;
mod ork;
mod secret;
mod strings;
#[cfg(test)]
mod walk;
mod wire;

use std::path::PathBuf;

use async_signal::{Signal, Signals};
use gpui_kit::prelude::*;
use gpui_kit::{
    App, Bounds, KeyBinding, Menu, MenuItem, Pixels, Size, TitlebarOptions, WindowBounds,
    WindowOptions, px, size,
};

gpui_kit::actions!(ork, [Quit]);

/// How large the window opens: with some room around it on every screen.
fn first_size(screens: impl Iterator<Item = Size<Pixels>>) -> Size<Pixels> {
    screens.fold(size(px(1320.), px(840.)), |fits, screen| {
        size(
            fits.width.min(screen.width - px(60.)),
            fits.height.min(screen.height - px(100.)),
        )
    })
}

/// The version of the repository. That in Cargo.toml says nothing.
pub const VERSION: &str = include_str!("../../VERSION").trim_ascii();

const HELP: &str = "The desktop window of ork: what its loops do, and what they ask.

  orkestra-desktop                  open the window
  orkestra-desktop --play <folder>  open it on recorded works, without ork
  orkestra-desktop --version        print the version
  orkestra-desktop --help           print this

ORK_PROGRAM names the ork to use, when it is not on PATH or in a usual place.";

/// The window system panics when it cannot start. Someone in a terminal gets a sentence instead.
fn say_why_it_cannot_start() {
    std::panic::set_hook(Box::new(|panic| {
        let why = panic.payload_as_str().unwrap_or("no reason given");
        let what = match why.starts_with("failed to connect to") {
            true => "needs a display",
            false => "cannot start",
        };
        eprintln!("orkestra-desktop {what}: {why}");
        std::process::exit(1);
    }));
}

/// The end of the session, `kill` and Ctrl+C in a terminal close the window as he would.
fn quit_when_told(cx: &App) {
    let Ok(mut signals) = Signals::new([Signal::Term, Signal::Int, Signal::Hup]) else {
        return;
    };
    cx.spawn(async move |cx| {
        if calm::next(&mut signals).await.is_some() {
            cx.update(|cx| cx.quit());
        }
    })
    .detach();
}

fn main() {
    let mut words = std::env::args().skip(1);
    let first = words.next();
    let folder = match (first.as_deref(), words.next()) {
        (Some("--version"), _) => return println!("orkestra-desktop {VERSION}"),
        (Some("--help" | "-h"), _) => return println!("{HELP}"),
        (Some("--play"), Some(folder)) => Some(PathBuf::from(folder)),
        (None, _) => None,
        _ => {
            eprintln!("{HELP}");
            std::process::exit(2);
        }
    };
    say_why_it_cannot_start();
    gpui_kit::application().run(|cx: &mut App| {
        gpui_kit::init(cx);
        calm::follow(cx);
        strings::load_fonts(cx);
        if cx.compositor_name() == "headless" {
            eprintln!(
                "orkestra-desktop needs a display: neither WAYLAND_DISPLAY nor DISPLAY is set"
            );
            std::process::exit(1);
        }
        drop(std::panic::take_hook());
        cx.bind_keys([KeyBinding::new("ctrl-q", Quit, None)]);
        cx.on_action(|_: &Quit, cx| cx.quit());
        cx.set_menus([Menu::new("ork").items([MenuItem::action("Quit ork", Quit)])]);
        cx.on_window_closed(|cx, _| cx.quit()).detach();
        quit_when_told(cx);

        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(Bounds::centered(
                None,
                first_size(cx.displays().iter().map(|d| d.bounds().size)),
                cx,
            ))),
            window_min_size: Some(size(px(960.), px(600.))),
            titlebar: Some(TitlebarOptions {
                title: Some("ork".into()),
                ..Default::default()
            }),
            app_id: Some("orkestra".into()),
            // Else a window without the focus gets only 30 frames a second.
            inactive_frame_interval: None,
            ..Default::default()
        };
        let opened = gpui_kit::open_window(options, cx, move |window, cx| {
            cx.new(|cx| strings::Strings::open(folder.as_deref(), window, cx))
        });
        cx.spawn(async move |_| {
            if let Err(e) = opened.await {
                eprintln!("orkestra-desktop cannot open its window: {e:#}");
                std::process::exit(1);
            }
        })
        .detach();
        cx.activate(true);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_window_opens_no_larger_than_a_screen() {
        let opens = |screens: &[(f32, f32)]| {
            let screens = screens.iter().map(|(w, h)| size(px(*w), px(*h)));
            first_size(screens)
        };
        assert_eq!(opens(&[]), size(px(1320.), px(840.)));
        assert_eq!(opens(&[(2560., 1440.)]), size(px(1320.), px(840.)));
        assert_eq!(
            opens(&[(2560., 1440.), (1280., 800.)]),
            size(px(1220.), px(700.))
        );
    }
}
