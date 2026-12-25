mod act;
mod ask;
mod desk;
mod detail;
mod feed;
mod format;
mod keep;
mod keys;
mod list;
mod model;
mod ork;
mod overview;
mod palette;
mod score;
mod score_paint;
mod score_tip;
mod status;
mod theme;
mod wire;

use gpui_kit::prelude::*;
use gpui_kit::{
    App, Bounds, KeyBinding, Menu, MenuItem, TitlebarOptions, WindowBounds, WindowOptions, px, size,
};

gpui_kit::actions!(ork, [Quit, Commands]);

/// The version of the repository. That in Cargo.toml says nothing.
pub const VERSION: &str = include_str!("../../VERSION").trim_ascii();

fn main() {
    if std::env::args().nth(1).as_deref() == Some("--version") {
        println!("orkestra-desktop {VERSION}");
        return;
    }
    gpui_kit::application().run(|cx: &mut App| {
        gpui_kit::init(cx);
        theme::load_fonts(cx);
        if cx.compositor_name() == "headless" {
            eprintln!(
                "orkestra-desktop needs a display: neither WAYLAND_DISPLAY nor DISPLAY is set"
            );
            std::process::exit(1);
        }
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
