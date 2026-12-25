//! Every question of the window whose yes does something that cannot be taken back, in a window without
//! a screen: a double click on the button that asks is never the yes, wherever on it the pointer is.

use gpui_kit::{
    AppContext as _, Bounds, Entity, Modifiers, MouseButton, MouseDownEvent, MouseUpEvent, Pixels,
    TestAppContext, VisualTestContext, point, px, size,
};
use std::time::Instant;

use crate::act::Act;
use crate::desk::Desk;
use crate::guide::Task;
use crate::machine::tests::done;
use crate::machine::{Need, Step};
use crate::model::State;
use crate::ork::{Output, Trouble};
use crate::wire::{self, tests::DAY};

const SIZES: [(f32, f32); 4] = [(960., 600.), (1100., 700.), (1280., 800.), (1920., 1080.)];

pub fn open(cx: &mut TestAppContext) -> (Entity<Desk>, &mut VisualTestContext) {
    cx.update(gpui_kit::init);
    let mut desk = None;
    let (_, cx) = cx.add_window_view(|window, cx| {
        let view = cx.new(|cx| Desk::new(window, cx));
        desk = Some(view.clone());
        gpui_kit::base::Root::new(view, window, cx)
    });
    (desk.unwrap(), cx)
}

pub fn click(cx: &mut VisualTestContext, x: Pixels, y: Pixels, count: usize) {
    let (position, modifiers, button) = (point(x, y), Modifiers::none(), MouseButton::Left);
    cx.simulate_event(MouseDownEvent {
        position,
        modifiers,
        button,
        click_count: count,
        first_mouse: false,
    });
    cx.simulate_event(MouseUpEvent {
        position,
        modifiers,
        button,
        click_count: count,
    });
}

pub fn place(cx: &mut VisualTestContext, id: &'static str) -> Bounds<Pixels> {
    cx.debug_bounds(id)
        .unwrap_or_else(|| panic!("no button {id}"))
}

/// Clicks twice on `asks` at five places. `reset` brings the question about anew, `went` says whether
/// it was answered. Not whether a command runs: without an ork that ends at once.
fn double_clicks(
    cx: &mut VisualTestContext,
    desk: &Entity<Desk>,
    (asks, yes): (&'static str, &'static str),
    reset: impl Fn(&mut Desk),
    went: impl Fn(&Desk) -> bool,
) {
    for (w, h) in SIZES {
        cx.simulate_resize(size(px(w), px(h)));
        for part in [0.04, 0.25, 0.5, 0.75, 0.96] {
            desk.update(cx, |desk, cx| {
                reset(desk);
                cx.notify();
            });
            cx.run_until_parked();
            let button = place(cx, asks);
            let x = button.left() + button.size.width * part;
            let y = button.center().y;
            click(cx, x, y, 1);
            let answer = place(cx, yes);
            assert!(
                !answer.intersects(&button),
                "{yes} at {w}: {answer:?} on {button:?}"
            );
            assert!(
                answer.right() <= px(w) && answer.bottom() <= px(h),
                "{yes} at {w} is out of sight"
            );
            click(cx, x, y, 2);
            assert!(
                !desk.read_with(cx, |desk, _| went(desk)),
                "{yes} at {w}, {part}"
            );
        }
    }
}

fn refuse(desk: &mut Desk, task: Task) {
    let guide = &mut desk.setup.guide;
    guide.doing = None;
    guide.forget(task);
    match task {
        Task::Install => guide.install(),
        _ => guide.start_update(),
    };
    guide.end(Ok(Output {
        code: Some(3),
        stdout: String::new(),
        stderr: "REFUSED: /home/ada/.config/systemd/user/ork-loop-runner.service starts another ork, /home/ada/src/orkestra/cli/ork.py. To go on with that ork, let a wrapper in ~/.local/bin/ork start it; --anyway installs this one beside it.".into(),
    }));
}

#[gpui_kit::test]
fn update_anyway(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    let reset = |desk: &mut Desk| {
        desk.setup.guide.got(Ok(done()), Instant::now());
        refuse(desk, Task::Update);
    };
    let went = |desk: &Desk| !desk.setup.guide.asks_beside(Task::Update);
    double_clicks(cx, &desk, ("update-anyway", "yes-update"), reset, went);
}

/// ork may ask for something new that nothing here can bring.
#[gpui_kit::test]
fn a_need_without_a_command_does_not_lock_the_setup(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    cx.simulate_resize(size(px(960.), px(600.)));
    let look = |cx: &mut VisualTestContext, ids: &[&str]| {
        let mut machine = crate::machine::tests::new();
        for need in &mut machine.needs {
            need.ok = true;
        }
        machine.needs.extend(ids.iter().map(|id| Need {
            id: id.to_string(),
            ok: false,
            text: "ork cannot find it".into(),
            fix: None,
        }));
        desk.update(cx, |desk, cx| {
            desk.setup.guide.got(Ok(machine), Instant::now());
            desk.setup.guide.show(None);
            cx.notify();
        });
        cx.run_until_parked();
        desk.read_with(cx, |desk, _| desk.setup.guide.wide(false))
    };
    assert_eq!(look(cx, &["moon"]), Some(Step::System));
    let button = place(cx, "go-on").center();
    click(cx, button.x, button.y, 1);
    cx.run_until_parked();
    let after = look(cx, &["moon"]);
    assert!(after.is_some_and(|s| s != Step::System), "{after:?}");
    assert_eq!(look(cx, &["moon", "memory"]), after, "room comes and goes");
    assert_eq!(look(cx, &["moon", "sun"]), Some(Step::System), "a new one");
    let kept = desk.read_with(cx, |desk, _| desk.setup.guide.memory.clone());
    assert_eq!(kept.skipped, ["moon"]);
}

/// The first work of somebody whose machine is too small for ork as it is set.
#[gpui_kit::test]
fn a_queued_work_that_cannot_start_is_not_all_quiet(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    let show = |cx: &mut VisualTestContext, ago: Option<i64>, runner: bool| {
        let mut held = serde_json::Value::Null;
        let now = wire::day(DAY).unwrap().now as i64;
        if let Some(ago) = ago {
            held = serde_json::json!({"since": now - ago, "why":
                "memory: 4.00 GB available - 0.00 GB reserved = 4.00 GB < min 6 GB"});
        }
        let mut day = wire::tests::held(held, |day| day["health"]["runner"] = runner.into());
        day.works.retain(|w| w.state == State::Queued);
        assert!(!day.works.is_empty());
        cx.update(|window, cx| desk.update(cx, |desk, cx| desk.show_day(day, window, cx)));
        cx.run_until_parked();
        desk.read_with(cx, |desk, _| (desk.title(), desk.story()))
    };
    assert_eq!(show(cx, None, true).0, "All quiet");
    let (title, story) = show(cx, Some(60), true);
    assert_eq!(title, "Nothing needs you");
    assert!(
        story.starts_with("ork has held work back since "),
        "{story}"
    );
    assert!(!story.contains("Choose"), "{story}");
    let (title, story) = show(cx, Some(400), true);
    assert_eq!(title, "Work waits for room on this machine");
    assert!(story.contains("Choose the waiting work"), "{story}");
    assert_eq!(
        show(cx, Some(400), false).0,
        "All quiet",
        "as without the key"
    );
}

#[gpui_kit::test]
fn install_anyway(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    let reset = |desk: &mut Desk| {
        desk.setup.guide.package = Some("/nowhere/ork.py".into());
        desk.setup.guide.got(Err(Trouble::Missing), Instant::now());
        refuse(desk, Task::Install);
        desk.setup.guide.open = true;
    };
    let went = |desk: &Desk| !desk.setup.guide.asks_beside(Task::Install);
    double_clicks(cx, &desk, ("anyway", "yes-install"), reset, went);
}

#[gpui_kit::test]
fn cancel_this_work(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    desk.update_in(cx, |desk, window, cx| {
        desk.show_day(wire::day(wire::tests::DAY).unwrap(), window, cx);
        desk.select(Some(388), window, cx);
    });
    let reset = |desk: &mut Desk| desk.acts.do_not_cancel();
    let went = |desk: &Desk| !desk.acts.asks_to_cancel(388);
    double_clicks(cx, &desk, ("cancel", "yes-cancel"), reset, went);
}

/// The command opens the step whose button costs money, and that button can come under the pointer.
#[gpui_kit::test]
fn turn_the_runner_on(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    let on = |desk: &Entity<Desk>, cx: &mut VisualTestContext| {
        desk.read_with(cx, |desk, _| desk.setup.guide.doing.is_some())
    };
    desk.update_in(cx, |desk, window, cx| {
        let mut machine = done();
        (machine.runner.on, machine.runner.check) = (false, false);
        desk.setup.guide.got(Ok(machine), Instant::now());
        desk.show_setup(Some(crate::machine::Step::Runner), window, cx);
    });
    cx.run_until_parked();
    let button = place(cx, "turn-on").center();
    click(cx, button.x, button.y, 2);
    assert!(!on(&desk, cx), "the second half of a double click");
    click(cx, button.x, button.y, 1);
    assert!(!on(&desk, cx), "nobody can have read it");
    std::thread::sleep(crate::act::NO_YES_BEFORE);
    click(cx, button.x, button.y, 1);
    assert!(on(&desk, cx));
}

/// A no and a close make room for other buttons, and those are not meant either.
#[gpui_kit::test]
fn a_double_click_on_no_or_close_starts_nothing(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    desk.update_in(cx, |desk, window, cx| {
        desk.show_day(wire::day(wire::tests::DAY).unwrap(), window, cx);
        desk.select(Some(377), window, cx);
        let work = desk.work().cloned().unwrap();
        desk.acts.write(&work, "Take (a).");
        desk.act(Act::Cancel, window, cx);
    });
    cx.run_until_parked();
    let sent = |desk: &Desk| {
        let said = desk.acts.said(377, Instant::now());
        said.is_some() || desk.acts.is_running(377).is_some()
    };
    let no = place(cx, "no-cancel").center();
    click(cx, no.x, no.y, 1);
    let send = place(cx, "send");
    assert!(send.contains(&no), "else this proves nothing: {send:?}");
    click(cx, no.x, no.y, 2);
    assert!(desk.read_with(cx, |desk, _| !sent(desk)));
    click(cx, no.x, no.y, 1);
    assert!(desk.read_with(cx, |desk, _| sent(desk)));

    desk.update(cx, |desk, cx| {
        let mut machine = done();
        machine.version = Some("0.0.1".into());
        machine.path = "/h/.local/share/orkestra-cli/0.0.1/cli/ork.py".into();
        desk.setup.home = "/h".into();
        let guide = &mut desk.setup.guide;
        guide.package = Some("/nowhere/ork.py".into());
        guide.got(Ok(machine), Instant::now());
        guide.turn(false);
        guide.end(Ok(Output {
            code: Some(1),
            stdout: String::new(),
            stderr: "ork: no".into(),
        }));
        cx.notify();
    });
    cx.run_until_parked();
    let close = place(cx, "close-notice").center();
    click(cx, close.x, close.y, 1);
    assert!(
        place(cx, "update").contains(&close),
        "else this proves nothing"
    );
    click(cx, close.x, close.y, 2);
    assert!(desk.read_with(cx, |desk, _| {
        let guide = &desk.setup.guide;
        guide.doing.is_none() && guide.outcome(Task::Update).is_none()
    }));
}

/// `Cancel this work…` of the command list only asks too.
#[gpui_kit::test]
fn a_question_from_the_keyboard_waits_as_well(cx: &mut TestAppContext) {
    let (desk, cx) = open(cx);
    desk.update_in(cx, |desk, window, cx| {
        desk.show_day(wire::day(wire::tests::DAY).unwrap(), window, cx);
        desk.select(Some(388), window, cx);
        desk.act(Act::Cancel, window, cx);
        desk.yes_cancel(window, cx);
        assert!(desk.acts.asks_to_cancel(388) && desk.acts.is_running(388).is_none());
    });
}
