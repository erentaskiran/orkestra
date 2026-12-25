//! The bar at the top of the window, for a desktop that leaves it to the window, as GNOME does. Where
//! the desktop draws its own, there is none. Edge and shadow come from gpui-kit, around the page.

use gpui_kit::component::{window_corner_radii, window_paddings};
use gpui_kit::prelude::*;
use gpui_kit::{
    Bounds, Context, Decorations, Div, MouseButton, PathBuilder, Pixels, Point, Role, Stateful,
    Window, WindowButton, WindowButtonLayout, WindowControls, canvas, div, point, px, size,
};

use crate::desk::Desk;
use crate::detail::single;
use crate::theme::{BASE, Palette, strong};

pub const HEIGHT: f32 = 32.;
/// The line around the window that gpui-kit draws.
const EDGE: f32 = 1.;

/// Where the window has room for its content, without shadow, edge and bar.
pub fn room(window: &Window) -> Bounds<Pixels> {
    let all = window.viewport_size();
    let Decorations::Client { tiling } = window.window_decorations() else {
        return Bounds::new(point(px(0.), px(0.)), all);
    };
    let pad = window_paddings(window);
    let edge = |tiled: bool| px(if tiled { 0. } else { EDGE });
    let left = pad.left + edge(tiling.left);
    let top = pad.top + edge(tiling.top) + px(HEIGHT);
    let right = pad.right + edge(tiling.right);
    let bottom = pad.bottom + edge(tiling.bottom);
    Bounds::new(
        point(left, top),
        size(all.width - left - right, all.height - top - bottom),
    )
}

/// A place that an event names, seen from the corner of the page. Events count from the corner of the
/// window, and with a bar of our own the page begins further in.
pub fn on_page(at: Point<Pixels>, window: &Window) -> Point<Pixels> {
    at - room(window).origin
}

/// The buttons of one side that this desktop has a use for. Closing is always one.
fn offered(side: &[Option<WindowButton>], can: WindowControls) -> Vec<WindowButton> {
    let use_of = |b: &WindowButton| match b {
        WindowButton::Minimize => can.minimize,
        WindowButton::Maximize => can.maximize,
        WindowButton::Close => true,
    };
    side.iter().flatten().copied().filter(use_of).collect()
}

/// Both sides, as the user has set them. A window without any way to close it would be a trap for
/// somebody who does not know the keys, so then the usual place has that one.
fn sides(layout: WindowButtonLayout, can: WindowControls) -> [Vec<WindowButton>; 2] {
    let [left, mut right] = [offered(&layout.left, can), offered(&layout.right, can)];
    if !left.iter().chain(&right).any(|b| *b == WindowButton::Close) {
        right.push(WindowButton::Close);
    }
    [left, right]
}

fn name(button: WindowButton, maximized: bool) -> &'static str {
    match button {
        WindowButton::Minimize => "Minimise the window",
        WindowButton::Maximize if maximized => "Give the window its size back",
        WindowButton::Maximize => "Maximise the window",
        WindowButton::Close => "Close the window",
    }
}

/// The sign on a button, in lines as thin as the ones of the page.
fn sign(button: WindowButton, maximized: bool, p: &Palette) -> impl IntoElement + use<> {
    let ink = p.ink2;
    canvas(
        |_, _, _| (),
        move |bounds, _, window, _| {
            let at = |x: f32, y: f32| bounds.origin + point(px(x), px(y));
            let lines: &[&[(f32, f32)]] = match button {
                WindowButton::Minimize => &[&[(0.5, 5.5), (9.5, 5.5)]],
                WindowButton::Close => &[&[(1., 1.), (9., 9.)], &[(9., 1.), (1., 9.)]],
                WindowButton::Maximize if maximized => &[
                    &[(0.5, 2.5), (7.5, 2.5), (7.5, 9.5), (0.5, 9.5), (0.5, 2.0)],
                    &[(2.5, 2.5), (2.5, 0.5), (9.5, 0.5), (9.5, 7.5), (7.5, 7.5)],
                ],
                WindowButton::Maximize => {
                    &[&[(0.5, 0.5), (9.5, 0.5), (9.5, 9.5), (0.5, 9.5), (0.5, 0.)]]
                }
            };
            for line in lines {
                let mut path = PathBuilder::stroke(px(1.2));
                path.move_to(at(line[0].0, line[0].1));
                for &(x, y) in &line[1..] {
                    path.line_to(at(x, y));
                }
                if let Ok(path) = path.build() {
                    window.paint_path(path, ink);
                }
            }
        },
    )
    .size(px(10.))
}

impl Desk {
    pub fn title_bar(&self, window: &Window, cx: &mut Context<Self>) -> Option<Div> {
        let Decorations::Client { .. } = window.window_decorations() else {
            return None;
        };
        let p = self.pal();
        let can = window.window_controls();
        let layout = cx.button_layout();
        let layout = layout.unwrap_or_else(WindowButtonLayout::linux_default);
        let maximized = window.is_maximized();
        let [left, right] = sides(layout, can).map(|side| {
            let buttons = side
                .into_iter()
                .map(|b| self.window_button(b, maximized, cx));
            let buttons: Vec<_> = buttons.collect();
            div().flex().flex_none().gap_1().children(buttons)
        });
        let ink = match window.is_window_active() {
            true => p.ink,
            false => p.ink3,
        };
        // Not at once with the press: the desktop would take the second click of a double click.
        let handle = div()
            .id("title-bar")
            .flex_1()
            .h_full()
            .flex()
            .items_center()
            .child(strong(BASE).pl_2().text_color(ink).child("ork"))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|desk, _, window, _| {
                    window.prevent_default();
                    desk.moving = true;
                }),
            )
            .on_mouse_move(
                cx.listener(|desk, e: &gpui_kit::MouseMoveEvent, window, _| {
                    if std::mem::take(&mut desk.moving) && e.dragging() {
                        window.start_window_move();
                    }
                }),
            )
            .on_click(move |e, window, _| {
                if e.click_count() == 2 && can.maximize {
                    window.zoom_window();
                }
            })
            .when(can.window_menu, |d| {
                d.on_mouse_down(MouseButton::Right, |e, window, _| {
                    window.show_window_menu(e.position)
                })
            });
        let corners = inner_corners(window, cx);
        Some(
            div()
                .flex_none()
                .h(px(HEIGHT))
                .px_2()
                .flex()
                .items_center()
                .bg(p.side)
                .rounded_tl(corners[0])
                .rounded_tr(corners[1])
                .border_b_1()
                .border_color(p.line)
                .child(left)
                .child(handle)
                .child(right),
        )
    }

    fn window_button(
        &self,
        button: WindowButton,
        maximized: bool,
        cx: &mut Context<Self>,
    ) -> Stateful<Div> {
        let p = self.pal();
        let (hover, ring) = (p.selected, p.ink2);
        let id = match button {
            WindowButton::Minimize => "window-minimise",
            WindowButton::Maximize => "window-maximise",
            WindowButton::Close => "window-close",
        };
        div()
            .id(id)
            .debug_selector(|| id.to_string())
            .role(Role::Button)
            .aria_label(name(button, maximized))
            // After everything in the page.
            .tab_index(20)
            .w(px(28.))
            .h(px(24.))
            .flex()
            .flex_none()
            .items_center()
            .justify_center()
            .rounded(px(3.))
            .border_1()
            .border_color(gpui_kit::transparent_black())
            .hover(move |s| s.bg(hover))
            .focus_visible(move |s| s.border_color(ring))
            .child(sign(button, maximized, &p))
            // The keys stay with the page.
            .on_mouse_down(MouseButton::Left, |_, window, _| window.prevent_default())
            .on_click(single(cx.listener(
                move |desk, _, window, _| match button {
                    WindowButton::Minimize => window.minimize_window(),
                    WindowButton::Maximize => window.zoom_window(),
                    WindowButton::Close => {
                        desk.last_things();
                        window.remove_window();
                    }
                },
            )))
    }
}

/// How round the page is inside the edge of the window: top left, top right, bottom left, bottom
/// right.
pub fn inner_corners(window: &Window, cx: &gpui_kit::App) -> [Pixels; 4] {
    let r = window_corner_radii(window, cx);
    let r = [r.top_left, r.top_right, r.bottom_left, r.bottom_right];
    r.map(|r| (r - px(EDGE)).max(px(0.)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use WindowButton::*;

    #[test]
    fn the_buttons_are_the_ones_of_the_desktop_and_one_closes() {
        let all = WindowControls::default();
        let gnome = WindowButtonLayout::parse("appmenu:close").unwrap();
        assert_eq!(sides(gnome, all), [vec![], vec![Close]]);
        let ubuntu = WindowButtonLayout::parse(":minimize,maximize,close").unwrap();
        assert_eq!(sides(ubuntu, all)[1], [Minimize, Maximize, Close]);
        let left = WindowButtonLayout::parse("close,minimize:").unwrap();
        assert_eq!(sides(left, all), [vec![Close, Minimize], vec![]]);
        let none = WindowButtonLayout::parse(":").unwrap();
        assert_eq!(sides(none, all), [vec![], vec![Close]]);
        let tiles = WindowControls {
            minimize: false,
            maximize: false,
            ..all
        };
        assert_eq!(sides(ubuntu, tiles)[1], [Close]);
    }

    #[test]
    fn every_button_has_a_name() {
        let names = [
            (Minimize, false),
            (Maximize, false),
            (Maximize, true),
            (Close, false),
        ];
        let names = names.map(|(b, m)| name(b, m));
        assert!(names.iter().all(|n| n.contains("the window")));
        assert_ne!(names[1], names[2]);
    }
}
