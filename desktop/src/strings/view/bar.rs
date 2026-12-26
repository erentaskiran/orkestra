//! The bar at the top of the window, for a desktop that leaves it to the window, as GNOME does. Where
//! the desktop draws its own, there is none. Edge and shadow come from gpui-kit, around the page.
use gpui_kit::component::window_paddings;
use gpui_kit::{
    Bounds, Decorations, Div, PathBuilder, Pixels, Point, Role, Stateful, WindowButton,
    WindowButtonLayout, WindowControls, point, size,
};

use super::*;

pub const HEIGHT: f32 = 24.;
const BUTTON: f32 = 34.;
/// The line around the window that gpui-kit draws.
const EDGE: f32 = 1.;

/// So far on both sides of the edge gpui-kit takes a press for a new size of the window. It hands the
/// press to the page all the same.
const GRIP: f32 = 4.;

/// Whether a press there is one on the edge.
pub fn is_on_edge(at: Point<Pixels>, window: &Window) -> bool {
    let Decorations::Client { tiling } = window.window_decorations() else {
        return false;
    };
    let (pad, all) = (window_paddings(window), window.viewport_size());
    let near = |tiled: bool, away: Pixels| !tiled && away <= px(GRIP);
    near(tiling.left, at.x - pad.left)
        || near(tiling.top, at.y - pad.top)
        || near(tiling.right, all.width - pad.right - at.x)
        || near(tiling.bottom, all.height - pad.bottom - at.y)
}

/// Where the window has room for its page, without shadow, edge and bar.
pub fn room(window: &Window) -> Bounds<Pixels> {
    let all = window.viewport_size();
    let Decorations::Client { tiling } = window.window_decorations() else {
        return Bounds::new(point(px(0.), px(0.)), all);
    };
    let pad = window_paddings(window);
    let edge = |tiled: bool| px(if tiled { 0. } else { EDGE });
    // The painter of the hairs counts in whole pixels from here.
    let dots = window.scale_factor();
    let whole = |at: Pixels| px((f32::from(at) * dots).round() / dots);
    let left = whole(pad.left + edge(tiling.left));
    let top = whole(pad.top + edge(tiling.top) + px(HEIGHT));
    let right = pad.right + edge(tiling.right);
    let bottom = pad.bottom + edge(tiling.bottom);
    Bounds::new(
        point(left, top),
        size(all.width - left - right, all.height - top - bottom),
    )
}

/// The buttons of the left and of the right side, as the user has set them, without those that this
/// desktop cannot do. A window that no button closes would be a trap, so one always does.
fn sides(layout: WindowButtonLayout, can: WindowControls) -> [Vec<WindowButton>; 2] {
    let works = |button: &WindowButton| match button {
        WindowButton::Minimize => can.minimize,
        WindowButton::Maximize => can.maximize,
        WindowButton::Close => true,
    };
    let [left, mut right] = [layout.left, layout.right]
        .map(|side| side.into_iter().flatten().filter(works).collect::<Vec<_>>());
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

/// The sign on a button, in lines as thin as the one of now.
fn sign(button: WindowButton, maximized: bool, look: Look) -> impl IntoElement + use<> {
    canvas(
        |_, _, _| (),
        move |bounds, _, window, _| {
            let at = |x: f32, y: f32| bounds.origin + point(px(x), px(y));
            let lines: &[&[(f32, f32)]] = match button {
                WindowButton::Minimize => &[&[(0.5, 5.5), (9.5, 5.5)]],
                WindowButton::Close => &[&[(1., 1.), (9., 9.)], &[(9., 1.), (1., 9.)]],
                WindowButton::Maximize if maximized => &[
                    &[(0.5, 2.5), (7.5, 2.5), (7.5, 9.5), (0.5, 9.5), (0.5, 2.)],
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
                    window.paint_path(path, look.ink);
                }
            }
        },
    )
    .size(px(10.))
}

impl Strings {
    /// None where the desktop draws the frame.
    pub(super) fn bar(&self, window: &Window, cx: &mut Context<Self>) -> Option<Div> {
        let Decorations::Client { .. } = window.window_decorations() else {
            return None;
        };
        let look = Look::of(self.is_dark(window));
        let can = window.window_controls();
        let layout = cx.button_layout();
        let layout = layout.unwrap_or_else(WindowButtonLayout::linux_default);
        let maximized = window.is_maximized();
        let [left, right] = sides(layout, can).map(|side| {
            let button = |button| Self::window_button(button, maximized, look, cx);
            let buttons: Vec<_> = side.into_iter().map(button).collect();
            div().flex().flex_none().children(buttons)
        });
        // Not at once with the press: the desktop would take the second click of a double click.
        let handle = div()
            .id("window-bar")
            .flex_1()
            .h_full()
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, _, window, _| {
                    window.prevent_default();
                    this.carries = true;
                }),
            )
            .on_mouse_move(cx.listener(|this, event: &MouseMoveEvent, window, _| {
                if std::mem::take(&mut this.carries) && event.dragging() {
                    window.start_window_move();
                }
            }))
            .on_click(move |event, window, _| {
                if event.click_count() == 2 && can.maximize {
                    window.zoom_window();
                }
            })
            .when(can.window_menu, |bar| {
                bar.on_mouse_down(MouseButton::Right, |event, window, _| {
                    window.show_window_menu(event.position);
                })
            });
        let bar = div().absolute().top_0().left_0().w_full().h(px(HEIGHT));
        Some(bar.flex().child(left).child(handle).child(right))
    }

    fn window_button(
        button: WindowButton,
        maximized: bool,
        look: Look,
        cx: &mut Context<Self>,
    ) -> Stateful<Div> {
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
            .w(px(BUTTON))
            .h(px(HEIGHT))
            .flex()
            .flex_none()
            .items_center()
            .justify_center()
            .hover(move |s| s.bg(look.rule))
            .child(sign(button, maximized, look))
            // The keys stay with the page.
            .on_mouse_down(MouseButton::Left, |_, window, _| window.prevent_default())
            .on_click(cx.listener(move |this, event: &ClickEvent, window, _| {
                // The second one of a double click would undo the first.
                if event.click_count() > 1 || is_on_edge(event.position(), window) {
                    return;
                }
                match button {
                    WindowButton::Minimize => window.minimize_window(),
                    WindowButton::Maximize => window.zoom_window(),
                    WindowButton::Close => {
                        this.last_things();
                        window.remove_window();
                    }
                }
            }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use WindowButton::*;

    #[test]
    fn the_buttons_are_the_ones_of_the_desktop_and_one_closes() {
        let all = WindowControls::default();
        let set = |layout| WindowButtonLayout::parse(layout).unwrap();
        assert_eq!(sides(set("appmenu:close"), all), [vec![], vec![Close]]);
        let three = set(":minimize,maximize,close");
        assert_eq!(sides(three, all)[1], [Minimize, Maximize, Close]);
        let left = set("close,minimize:");
        assert_eq!(sides(left, all), [vec![Close, Minimize], vec![]]);
        assert_eq!(sides(set(":"), all), [vec![], vec![Close]]);
        let tiles = WindowControls {
            minimize: false,
            maximize: false,
            ..all
        };
        assert_eq!(sides(three, tiles)[1], [Close]);
    }
}
