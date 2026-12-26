//! The window itself, without a screen: what it does when it opens, is clicked and goes.
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::thread;

use gpui_kit::{Focusable, TestAppContext, VisualTestContext, size};

use super::*;
use crate::guide::{NO_YES_BEFORE, Task};
use crate::keep::Keeper;
use crate::machine::{self, Step};
use crate::ork::tests::Fake;
use crate::ork::{Call, Live};
use crate::strings::start::{self, Does};

/// The guard on the memory belongs to the whole program, so one window is open at a time.
static ONE: Mutex<()> = Mutex::new(());

/// It waits for its start in the recorded snapshot.
const QUEUED: u32 = 389;

/// An ork that shows this snapshot and writes down what it is told.
fn ork(snapshot: &str) -> String {
    let fixtures = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures");
    format!(
        r#"case "$1" in snapshot) cat {fixtures}/{snapshot};;
        *) echo "$*" >> "$(dirname "$0")/did";; esac"#
    )
}

struct Home {
    ork: Fake,
    _alone: MutexGuard<'static, ()>,
}

impl Home {
    fn new(name: &str) -> Self {
        Self::showing(name, "day.json")
    }

    fn showing(name: &str, snapshot: &str) -> Self {
        Self {
            _alone: ONE.lock().unwrap_or_else(PoisonError::into_inner),
            ork: Fake::new(name, &ork(snapshot)),
        }
    }

    fn keeper(&self) -> Keeper {
        let state = self.ork.0.join("state");
        Keeper::open(|name| (name == "XDG_STATE_HOME").then(|| state.clone().into()))
    }

    fn did(&self) -> String {
        std::fs::read_to_string(self.ork.0.join("did")).unwrap_or_default()
    }

    /// Opens the window and waits until it shows the works.
    fn open<'a>(&self, cx: &'a mut TestAppContext) -> (Entity<Strings>, &'a mut VisualTestContext) {
        cx.update(|cx| {
            gpui_kit::init(cx);
            crate::strings::load_fonts(cx);
            cx.set_reduce_motion(true);
        });
        let program = self.ork.program();
        let (client, wire) = Client::open(move || Ok(program.clone()));
        let keeper = self.keeper();
        let mut strings = None;
        let (_, cx) = cx.add_window_view(|window, cx| {
            let view = cx.new(|cx| Strings::new(client, Some(wire), keeper, window, cx));
            strings = Some(view.clone());
            gpui_kit::base::Root::new(view, window, cx)
        });
        let strings = strings.unwrap();
        cx.simulate_resize(size(px(1320.), px(840.)));
        until(cx, &strings, |s| s.loaded && s.day_of_ork.is_some());
        strings.update_in(cx, |s, window, cx| {
            let ready = Ok(machine::tests::done());
            s.setup.guide.got(ready, Instant::now());
            s.settle_setup(window, cx);
        });
        (strings, cx)
    }
}

fn until(cx: &mut VisualTestContext, strings: &Entity<Strings>, so: impl Fn(&Strings) -> bool) {
    let begin = Instant::now();
    while begin.elapsed() < Duration::from_secs(10) {
        cx.executor().advance_clock(LOOK);
        cx.run_until_parked();
        if strings.read_with(cx, |s, _| so(s)) {
            return;
        }
        thread::sleep(Duration::from_millis(5));
    }
    panic!("the window never came so far");
}

fn press(cx: &mut VisualTestContext, strings: &Entity<Strings>, keys: &[Key]) {
    strings.update_in(cx, |s, window, cx| {
        for key in keys {
            s.press(*key, window, cx);
        }
    });
    cx.run_until_parked();
}

/// Puts the hand on the work that waits for its start.
fn take_the_queued(cx: &mut VisualTestContext, strings: &Entity<Strings>) {
    strings.update(cx, |s, cx| {
        s.hand.take(Pick::Work(QUEUED));
        s.with_hand(|_, _| ());
        assert_eq!(s.pick, Some(Pick::Work(QUEUED)));
        cx.notify();
    });
    cx.run_until_parked();
}

fn is_held(strings: &Entity<Strings>, cx: &VisualTestContext) -> bool {
    strings.read_with(cx, |s, _| !s.hand.is_queued(QUEUED, &s.model))
}

#[gpui_kit::test]
fn what_could_still_be_taken_back_goes_out_when_the_window_goes(cx: &mut TestAppContext) {
    let home = Home::new("window-closes");
    let (strings, cx) = home.open(cx);
    take_the_queued(cx, &strings);
    press(cx, &strings, &[Key::X, Key::Enter]);
    assert!(is_held(&strings, cx));
    assert!(!home.did().contains("loop cancel L389\n"));
    cx.quit();
    assert!(home.did().contains("loop cancel L389\n"), "{}", home.did());
}

#[gpui_kit::test]
fn words_that_did_not_go_out_are_there_in_the_next_window(cx: &mut TestAppContext) {
    let home = Home::new("window-drafts");
    let ask = AskId {
        work: 377,
        number: 0,
    };
    let mut kept = home.keeper().kept().clone();
    kept.words.insert(ask, "Take the second one".into());
    home.keeper().last(kept).unwrap().run();
    let (strings, cx) = home.open(cx);
    let words = strings.read_with(cx, |s, _| s.hand.words(ask).to_owned());
    assert_eq!(words, "Take the second one");
    strings.update(cx, |s, _| {
        s.hand.field = Some(Field::Words(ask));
        s.with_hand(|hand, world| hand.write("Take the third one", world));
    });
    cx.quit();
    assert_eq!(home.keeper().kept().words[&ask], "Take the third one");
}

#[gpui_kit::test]
fn nobody_reads_the_memory_while_the_token_is_written(cx: &mut TestAppContext) {
    use rustix::process::{DumpableBehavior, dumpable_behavior};
    let home = Home::new("window-token");
    let (strings, cx) = home.open(cx);
    let mut show = |step| {
        strings.update_in(cx, |s, window, cx| s.show_ork(Some(step), window, cx));
        dumpable_behavior().unwrap()
    };
    assert_eq!(show(Step::Token), DumpableBehavior::NotDumpable);
    assert_eq!(show(Step::Repo), DumpableBehavior::Dumpable);
}

#[gpui_kit::test]
fn the_second_of_two_clicks_does_not_do_what_the_first_has_prepared(cx: &mut TestAppContext) {
    let home = Home::new("window-clicks");
    let (strings, cx) = home.open(cx);
    take_the_queued(cx, &strings);
    let click = |cx: &mut VisualTestContext, key: Key| {
        strings.update_in(cx, |s, window, cx| {
            let place = s.tools.as_ref().and_then(|tools| tools.places.of(key));
            let (x, y) = place.unwrap_or_else(|| panic!("{key:?} is not drawn"));
            s.click(x, y, window, cx);
        });
        cx.run_until_parked();
    };
    click(cx, Key::X);
    click(cx, Key::Enter);
    assert!(!is_held(&strings, cx));
    strings.update(cx, |s, _| s.prepared -= TWICE);
    click(cx, Key::Enter);
    assert!(is_held(&strings, cx));
}

#[gpui_kit::test]
fn a_step_that_has_just_come_takes_no_costly_click(cx: &mut TestAppContext) {
    let home = Home::new("window-early");
    let (strings, cx) = home.open(cx);
    let mut log_in = |wait| {
        strings.update_in(cx, |s, window, cx| {
            s.show_ork(Some(Step::Git), window, cx);
            s.setup.wide_since -= wait;
            s.do_it(Does::LogIn, window, cx);
            s.setup.guide.is_doing(Task::Login).is_some()
        })
    };
    assert!(!log_in(Duration::ZERO));
    assert!(log_in(NO_YES_BEFORE));
}

#[gpui_kit::test]
fn a_login_that_nobody_can_follow_any_more_ends_with_the_window(cx: &mut TestAppContext) {
    let home = Home::new("window-children");
    let (strings, cx) = home.open(cx);
    let login = Fake::new(
        "window-login",
        r#"d="$(dirname "$0")"; echo $$ > "$d/new"; mv "$d/new" "$d/pid"; exec sleep 30"#,
    );
    let program = login.program();
    strings.update(cx, |s, _| {
        s.setup.guide.log_in();
        s.setup.live = Some(Live::start(move || Ok(program), Call::new(["auth"])));
    });
    until(cx, &strings, |_| login.0.join("pid").exists());
    let pid = std::fs::read_to_string(login.0.join("pid")).unwrap();
    let runs = || std::path::Path::new("/proc").join(pid.trim()).exists();
    assert!(runs());
    cx.quit();
    assert!(!runs());
}

#[gpui_kit::test]
fn without_github_the_first_work_has_its_own_page(cx: &mut TestAppContext) {
    let home = Home::showing("window-first", "empty.json");
    let (strings, cx) = home.open(cx);
    press(cx, &strings, &[Key::N]);
    let view = |cx: &mut VisualTestContext| strings.read_with(cx, |s, _| s.hand.view);
    assert_eq!(view(cx), View::All, "an issue carries it");
    press(cx, &strings, &[Key::Escape]);
    strings.update(cx, |s, _| {
        let mut machine = machine::tests::done();
        machine
            .repos
            .iter_mut()
            .for_each(|r| r.landing = Some("local".into()));
        s.setup.guide.got(Ok(machine), Instant::now());
    });
    // At once: the next look at this machine finds no ork.
    let writes = strings.update_in(cx, |s, window, cx| {
        s.press(Key::N, window, cx);
        let field = &s.setup.work[0];
        field.read(cx).focus_handle(cx).is_focused(window)
    });
    assert!(writes, "what he types now goes into the first line");
    assert_eq!(view(cx), View::Page);
    press(cx, &strings, &[Key::Escape]);
    strings.update(cx, |s, _| {
        s.model.work(QUEUED).tell(super::super::model::Facts {
            queued: Some(1),
            ..Default::default()
        });
        assert!(!s.is_empty());
    });
    press(cx, &strings, &[Key::N]);
    assert_eq!(view(cx), View::Page, "the next work begins there too");
}

#[gpui_kit::test]
fn the_page_of_the_first_work_names_only_what_stops_its_start(cx: &mut TestAppContext) {
    let home = Home::showing("window-lacks", "empty.json");
    let (strings, cx) = home.open(cx);
    strings.update_in(cx, |s, window, cx| {
        let mut page = |lacks: Option<&str>, runs: bool| {
            let mut machine = machine::tests::done();
            for repo in &mut machine.repos {
                repo.landing = Some("local".into());
            }
            let need = machine.needs.iter_mut().find(|n| Some(&*n.id) == lacks);
            need.into_iter().for_each(|n| n.ok = false);
            machine.runner.on = runs;
            s.setup.guide.got(Ok(machine), Instant::now());
            s.show_ork(Some(Step::Work), window, cx);
            let page = start::page(&s.scene(cx));
            let words = page.parts.iter().map(|p| p.words.clone());
            words.collect::<Vec<_>>().join(" ")
        };
        let (ready, stopped) = ("The tests pass.", "does not start before");
        let words = page(None, true);
        assert!(words.contains(ready) && !words.contains(stopped), "{words}");
        let words = page(Some("timeout"), true);
        assert!(
            !words.contains(ready) && !words.contains(stopped),
            "{words}"
        );
        let words = page(None, false);
        assert!(!words.contains(ready) && words.contains(stopped), "{words}");
    });
}

/// A desktop like GNOME leaves the frame to the window.
#[gpui_kit::test]
fn only_a_window_without_a_frame_has_a_bar_and_its_page_lies_below(cx: &mut TestAppContext) {
    let home = Home::new("bar");
    let (strings, cx) = home.open(cx);
    let click_on_the_day = |cx: &mut VisualTestContext| {
        cx.run_until_parked();
        let day = strings.read_with(cx, |s, _| {
            let (x, y) = s.tools.as_ref().unwrap().places.of(Key::D).unwrap();
            gpui_kit::point(px(s.corner.0 + x), px(s.corner.1 + y))
        });
        cx.simulate_click(day, Default::default());
        strings.update(cx, |s, _| std::mem::replace(&mut s.hand.view, View::All))
    };
    assert_eq!(click_on_the_day(cx), View::Day);
    assert_eq!(strings.read_with(cx, |s, _| s.corner), (0., 0.));
    assert_eq!(cx.debug_bounds("window-close"), None);

    let window = cx.update(|window, _| window.window_handle());
    let tiling = gpui_kit::Tiling::default();
    let own = gpui_kit::Decorations::Client { tiling };
    cx.simulate_window_decorations_change(window, own);
    cx.simulate_resize(size(px(1280.), px(800.)));
    strings.update(cx, |_, cx| cx.notify());
    assert_eq!(click_on_the_day(cx), View::Day);
    let close = cx.debug_bounds("window-close").unwrap();
    let (corner, page) = strings.read_with(cx, |s, _| (s.corner, s.size));
    assert!(close.bottom() <= px(corner.1 + 0.5) && close.left() > px(1000.));
    assert!(corner.0 + page.0 < 1280. && corner.1 + page.1 < 800.);
    cx.simulate_click(close.center(), Default::default());
    assert!(
        strings.read_with(cx, |s, _| s.closed),
        "the last things are done"
    );
}

fn wheel(cx: &mut VisualTestContext, x: f32, notches: f32) {
    cx.simulate_event(ScrollEvent {
        position: gpui_kit::point(px(x), px(500.)),
        delta: gpui_kit::ScrollDelta::Lines(gpui_kit::point(0., notches * 3.)),
        ..Default::default()
    });
    cx.run_until_parked();
}

#[gpui_kit::test]
fn the_wheel_goes_through_time_on_the_left_and_through_the_list_on_the_right(
    cx: &mut TestAppContext,
) {
    let home = Home::new("wheel");
    let (strings, cx) = home.open(cx);
    let follows = |cx: &mut VisualTestContext| strings.read_with(cx, |s, _| s.hand.follows);
    wheel(cx, 300., -1.);
    assert!(follows(cx), "one notch by accident does not leave now");
    (0..6).for_each(|_| wheel(cx, 300., -1.));
    assert!(!follows(cx));
    (0..200).for_each(|_| wheel(cx, 300., 3.));
    assert!(follows(cx));

    strings.update(cx, |s, cx| {
        let start = s.end() - 600.;
        for id in 5000..5060 {
            let step = r#"{"k":"unit","t":START,"u":"LID/u1","is":"start","role":"green"}"#;
            let step = step.replace("START", &start.to_string());
            let step = step.replace("ID", &id.to_string());
            s.model.take(serde_json::from_str(&step).unwrap());
        }
        cx.notify();
    });
    cx.run_until_parked();
    let first = |cx: &mut VisualTestContext| strings.read_with(cx, |s, _| s.first_row);
    assert_eq!(first(cx), 0);
    wheel(cx, 1200., -1.);
    assert_eq!(first(cx), 3);
    assert!(follows(cx), "time stays");
    wheel(cx, 1200., 2.);
    assert_eq!(first(cx), 0);
}

#[gpui_kit::test]
fn an_undecided_work_of_three_days_ago_is_never_away(cx: &mut TestAppContext) {
    let home = Home::new("undecided");
    let (strings, cx) = home.open(cx);
    strings.update(cx, |s, _| {
        let ended = Some(s.end() - 3. * 86400.);
        s.model.work(7).tell(super::super::model::Facts {
            ended,
            ..Default::default()
        });
        let there = |s: &Strings| s.hand.ended(&s.model).iter().any(|w| w.id == 7);
        assert!(there(s));
        for _ in 0..3 {
            s.cleaned = -1000.;
            s.forget_old_works();
            assert!(there(s));
        }
    });
}
