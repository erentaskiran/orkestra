//! What the mouse points at, in a window without a screen: once with the frame of the desktop, once with
//! our own bar, for which the page begins further in than the window.

use gpui_kit::{
    Decorations, Entity, Modifiers, MouseButton, MouseDownEvent, MouseMoveEvent, MouseUpEvent,
    PinchEvent, Pixels, Point, ScrollDelta, ScrollEvent, TestAppContext, Tiling, TouchPhase,
    VisualTestContext, point, px, size,
};

use crate::bar;
use crate::desk::Desk;
use crate::theme::LIST_W;
use crate::wire::{self, tests::DAY};
use crate::yes::{click, open, place};

const NONE: Modifiers = Modifiers {
    control: false,
    alt: false,
    shift: false,
    platform: false,
    function: false,
};

/// A window with a day in it, for each kind of frame.
fn framed(cx: &mut TestAppContext, own_bar: bool) -> (Entity<Desk>, &mut VisualTestContext) {
    let (desk, cx) = open(cx);
    let frame = match own_bar {
        true => Decorations::Client {
            tiling: Tiling::default(),
        },
        false => Decorations::Server,
    };
    let window = cx.update(|window, _| window.window_handle());
    cx.simulate_window_decorations_change(window, frame);
    cx.simulate_resize(size(px(1280.), px(800.)));
    cx.update(|window, cx| {
        desk.update(cx, |desk, cx| {
            desk.show_day(wire::day(DAY).unwrap(), window, cx)
        })
    });
    cx.run_until_parked();
    let begins = cx.update(|window, _| bar::room(window).origin);
    assert_eq!(begins != point(px(0.), px(0.)), own_bar);
    (desk, cx)
}

fn move_to(cx: &mut VisualTestContext, position: Point<Pixels>, held: Option<MouseButton>) {
    cx.simulate_event(MouseMoveEvent {
        position,
        pressed_button: held,
        modifiers: NONE,
    });
}

fn press(cx: &mut VisualTestContext, position: Point<Pixels>) {
    cx.simulate_event(MouseDownEvent {
        position,
        modifiers: NONE,
        button: MouseButton::Left,
        click_count: 1,
        first_mouse: false,
    });
}

fn release(cx: &mut VisualTestContext, position: Point<Pixels>) {
    cx.simulate_event(MouseUpEvent {
        position,
        modifiers: NONE,
        button: MouseButton::Left,
        click_count: 1,
    });
}

/// The rows of the score, with the names of their places in the window.
fn rows(cx: &mut VisualTestContext, desk: &Entity<Desk>) -> Vec<(u32, &'static str)> {
    let ids: Vec<u32> = desk.read_with(cx, |desk, cx| desk.rows(cx).iter().map(|w| w.id).collect());
    let name = |id: u32| &*Box::leak(format!("score-{id}").into_boxed_str());
    ids.into_iter().map(|id| (id, name(id))).collect()
}

fn hovered(cx: &mut VisualTestContext, desk: &Entity<Desk>) -> Option<u32> {
    cx.update(|window, cx| {
        let desk = desk.read(cx);
        let works: Vec<_> = desk.rows(cx).into_iter().cloned().collect();
        let g = desk.geometry(works.len(), window);
        desk.hovered(&works, 0, &g).map(|(_, work, _)| work.id)
    })
}

fn tip_and_click(cx: &mut TestAppContext, own_bar: bool) {
    let (desk, cx) = framed(cx, own_bar);
    for (id, name) in rows(cx, &desk) {
        let row = place(cx, name);
        for x in [px(40.), px(LIST_W) + px(200.)] {
            let at = point(row.left() + x, row.center().y);
            move_to(cx, at, None);
            assert_eq!(hovered(cx, &desk), Some(id), "own bar: {own_bar}, at {x:?}");
            let tip = place(cx, "tip");
            assert_eq!(tip.left(), at.x + px(12.), "L{id}");
            let near = (tip.top() - at.y).abs().min((tip.bottom() - at.y).abs());
            assert!(near < px(20.), "L{id}: {tip:?} for {at:?}");
            click(cx, at.x, at.y, 1);
            assert_eq!(desk.read_with(cx, |desk, _| desk.selected), Some(id));
        }
    }
}

#[gpui_kit::test]
fn the_tip_and_the_click_mean_the_row_under_the_mouse(cx: &mut TestAppContext) {
    tip_and_click(cx, false);
}

#[gpui_kit::test]
fn so_they_do_with_our_own_bar(cx: &mut TestAppContext) {
    tip_and_click(cx, true);
}

fn zoom(cx: &mut TestAppContext, own_bar: bool) {
    let (desk, cx) = framed(cx, own_bar);
    let (_, name) = rows(cx, &desk)[0];
    let row = place(cx, name);
    let at = row.left() + px(LIST_W) + px(500.);
    let position = point(at, row.center().y);
    let under = |cx: &mut VisualTestContext| {
        cx.update(|window, cx| {
            let view = desk.read(cx).geometry(1, window).view;
            (view.from + 500. / view.per_second, view.per_second)
        })
    };
    for pinch in [false, true] {
        let (time, scale) = under(cx);
        match pinch {
            true => cx.simulate_event(PinchEvent {
                position,
                delta: 0.5,
                modifiers: NONE,
                phase: TouchPhase::Moved,
            }),
            false => cx.simulate_event(ScrollEvent {
                position,
                delta: ScrollDelta::Pixels(point(px(0.), px(40.))),
                modifiers: Modifiers {
                    control: true,
                    ..NONE
                },
                touch_phase: TouchPhase::Moved,
                ..ScrollEvent::default()
            }),
        }
        let (after, larger) = under(cx);
        assert!(larger > scale * 1.4, "own bar: {own_bar}, pinch: {pinch}");
        let moved = (after - time).abs() * larger;
        assert!(
            moved < 0.01,
            "own bar: {own_bar}, pinch: {pinch}: {moved} px"
        );
    }
}

#[gpui_kit::test]
fn the_time_under_the_mouse_stays_there_in_a_zoom(cx: &mut TestAppContext) {
    zoom(cx, false);
}

#[gpui_kit::test]
fn so_it_does_with_our_own_bar(cx: &mut TestAppContext) {
    zoom(cx, true);
}

/// The edge of the score goes where the mouse goes.
#[gpui_kit::test]
fn the_score_is_pulled_to_the_mouse(cx: &mut TestAppContext) {
    let (desk, cx) = framed(cx, true);
    let top = |cx: &mut VisualTestContext| {
        cx.update(|window, cx| {
            let desk = desk.read(cx);
            let g = desk.geometry(desk.rows(cx).len(), window);
            bar::room(window).top() + px(g.top)
        })
    };
    let from = point(px(600.), top(cx));
    press(cx, from);
    let to = from - point(px(0.), px(60.));
    move_to(cx, to, Some(MouseButton::Left));
    assert_eq!(top(cx), to.y);
    release(cx, to);
    move_to(cx, from, Some(MouseButton::Left));
    assert_eq!(top(cx), to.y, "it was let go");
}

/// Let go below the bar, outside the window, or where nobody heard of it: the next drag over the bar
/// does not take the window along.
#[gpui_kit::test]
fn a_press_on_the_bar_ends_wherever_it_is_let_go(cx: &mut TestAppContext) {
    let (desk, cx) = framed(cx, true);
    let on_bar = cx.update(|window, _| bar::room(window).origin + point(px(300.), px(-16.)));
    let moving = |cx: &mut VisualTestContext| desk.read_with(cx, |desk, _| desk.moving);
    for end in [
        point(px(640.), px(300.)),
        point(px(640.), px(700.)),
        point(px(-40.), px(-40.)),
        point(px(5000.), px(10.)),
    ] {
        press(cx, on_bar);
        assert!(moving(cx));
        release(cx, end);
        assert!(!moving(cx), "let go at {end:?}");
    }
    press(cx, on_bar);
    move_to(cx, point(px(640.), px(300.)), None);
    assert!(!moving(cx), "the end of the press was never told");
}
