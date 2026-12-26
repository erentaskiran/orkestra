mod act;
mod ask;
mod bar;
mod desk;
mod detail;
mod feed;
mod format;
mod guide;
mod keep;
mod keys;
mod lack;
mod list;
mod machine;
mod making;
mod model;
mod ork;
mod overview;
mod palette;
#[cfg(test)]
mod pointer;
mod score;
mod score_paint;
mod score_tip;
mod secret;
mod setup;
mod setup_page;
mod setup_steps;
mod status;
mod theme;
#[cfg(test)]
mod walk;
mod wire;
#[cfg(test)]
mod yes;

use gpui_kit::prelude::*;
use gpui_kit::{
    App, Bounds, KeyBinding, Menu, MenuItem, TitlebarOptions, WindowBounds, WindowOptions, px, size,
};

gpui_kit::actions!(ork, [Quit, Commands]);

/// The version of the repository. That in Cargo.toml says nothing.
pub const VERSION: &str = include_str!("../../VERSION").trim_ascii();

const HELP: &str = "The desktop window of ork: what its loops do, and what they ask.

  orkestra-desktop             open the window
  orkestra-desktop --version   print the version
  orkestra-desktop --help      print this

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

fn main() {
    match std::env::args().nth(1).as_deref() {
        Some("--version") => return println!("orkestra-desktop {VERSION}"),
        Some("--help" | "-h") => return println!("{HELP}"),
        _ => {}
    }
    say_why_it_cannot_start();
    gpui_kit::application().run(|cx: &mut App| {
        gpui_kit::init(cx);
        theme::load_fonts(cx);
        if cx.compositor_name() == "headless" {
            eprintln!(
                "orkestra-desktop needs a display: neither WAYLAND_DISPLAY nor DISPLAY is set"
            );
            std::process::exit(1);
        }
        drop(std::panic::take_hook());
        cx.bind_keys([
            KeyBinding::new("ctrl-q", Quit, None),
            KeyBinding::new("ctrl-k", Commands, None),
        ]);
        cx.on_action(|_: &Quit, cx| cx.quit());
        cx.set_menus([Menu::new("ork").items([
            MenuItem::action("Commands", Commands),
            MenuItem::separator(),
            MenuItem::action("Quit ork", Quit),
        ])]);
        cx.on_window_closed(|cx, _| cx.quit()).detach();

        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(Bounds::centered(
                None,
                size(px(1320.), px(840.)),
                cx,
            ))),
            window_min_size: Some(size(px(960.), px(600.))),
            titlebar: Some(TitlebarOptions {
                title: Some("ork".into()),
                ..Default::default()
            }),
            app_id: Some("orkestra".into()),
            ..Default::default()
        };
        let opened = gpui_kit::open_window(options, cx, |window, cx| {
            cx.new(|cx| desk::Desk::new(window, cx))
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
