//! The setup: one row for each step. The names stand left of the line that runs down the whole
//! window, and what there is to do stands right of it.

use gpui_kit::component::input::{Input, InputState};
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Entity, FontWeight, Role, SharedString, Stateful, Window, div, px};

use crate::VERSION;
use crate::desk::Desk;
use crate::detail::{MAIN_W, question, quiet_button, single};
use crate::guide::{Outcome, Task};
use crate::machine::{Machine, Standing, Step};
use crate::ork::{Trouble, is_installed_by_us};
use crate::theme::{BASE, LIST_W, Palette, READ, SMALL, TITLE, mono, strong, text};

const ROW_H: f32 = 40.;

/// The button for the one thing that a step waits for.
pub fn main_button(
    id: &'static str,
    name: &'static str,
    ready: bool,
    p: &Palette,
) -> Stateful<Div> {
    let ring = p.ink;
    div()
        .id(id)
        .debug_selector(|| id.to_string())
        .role(Role::Button)
        .aria_label(name)
        .tab_index(0)
        .h(px(30.))
        .px_3()
        .flex()
        .flex_none()
        .items_center()
        .rounded(px(3.))
        .border_1()
        .map(|d| match ready {
            true => d
                .bg(p.you)
                .border_color(p.you)
                .text_color(p.on_you)
                .cursor_pointer(),
            false => d.bg(p.selected).border_color(p.selected).text_color(p.ink2),
        })
        .focus_visible(move |s| s.border_color(ring))
        .child(strong(BASE).child(name))
}

/// Another way to go, or a small help. Reached with Tab, which the normal window does not need.
pub fn side_button(
    id: impl Into<gpui_kit::ElementId>,
    name: impl Into<SharedString>,
    p: &Palette,
) -> Stateful<Div> {
    let ring = p.ink2;
    quiet_button(id, name, p)
        .tab_index(0)
        .border_1()
        .border_color(gpui_kit::transparent_black())
        .focus_visible(move |s| s.border_color(ring))
}

pub fn words(s: impl Into<SharedString>) -> Div {
    text(READ)
        .line_height(px(23.))
        .max_w(px(MAIN_W))
        .child(s.into())
}

pub fn small_words(s: impl Into<SharedString>, p: &Palette) -> Div {
    text(BASE)
        .line_height(px(20.))
        .max_w(px(MAIN_W))
        .text_color(p.ink2)
        .child(s.into())
}

/// What a field holds while a command runs with it. A disabled field would still take Tab, before “Cancel”.
pub fn still(value: impl Into<SharedString>, p: &Palette) -> Div {
    text(READ)
        .h(px(32.))
        .px_3()
        .flex()
        .items_center()
        .text_color(p.ink3)
        .child(div().min_w_0().truncate().child(value.into()))
}

impl Desk {
    pub fn setup_page(
        &mut self,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let p = self.pal();
        let has_work = self.has_work();
        let wide = self.setup.guide.wide(has_work);
        let installs = self.setup.guide.installs();
        let mut rows: Vec<Div> = vec![self.setup_head(cx)];
        for (i, step) in Step::ALL.into_iter().enumerate() {
            let standing = self.setup.guide.standing(step, has_work);
            let known = self.setup.guide.machine.is_some() && !installs;
            let cell = if wide == Some(step) {
                self.wide_step(step, window, cx)
            } else if known && standing != Standing::Open {
                self.done_line(step, standing, cx)
            } else {
                div()
            };
            let color = match standing {
                _ if wide == Some(step) => p.ink,
                Standing::Open => p.ink3,
                _ => p.ink2,
            };
            let mark = match standing {
                _ if wide == Some(step) => div().w(px(8.)).h(px(8.)).bg(p.you),
                Standing::Done if known => done_mark(&p),
                Standing::Note if known => {
                    div().w(px(8.)).h(px(8.)).border_1().border_color(p.ink2)
                }
                _ => div().w(px(8.)),
            };
            let name = div()
                .h(px(ROW_H))
                .pl_4()
                .flex()
                .items_center()
                .text_color(color)
                .child(
                    mono(12.)
                        .w(px(24.))
                        .text_color(p.ink3)
                        .child(format!("{}", i + 1)),
                )
                .child(
                    div()
                        .flex_1()
                        .when(wide == Some(step), |d| d.font_weight(FontWeight::MEDIUM))
                        .child(step.name()),
                )
                .child(div().w(px(24.)).flex().child(mark));
            rows.push(self.setup_row(name, cell, wide == Some(step)));
        }
        let side = div()
            .absolute()
            .top_0()
            .bottom_0()
            .left_0()
            .w(px(LIST_W))
            .bg(p.side)
            .border_r_1()
            .border_color(p.line);
        let rows = div()
            .id("setup")
            .size_full()
            .flex()
            .flex_col()
            .overflow_y_scroll()
            .track_scroll(&self.setup.scroll)
            .children(rows);
        div().relative().flex_1().min_h_0().child(side).child(rows)
    }

    fn setup_row(&self, name: Div, cell: Div, wide: bool) -> Div {
        let p = self.pal();
        div()
            .flex()
            .flex_none()
            .child(
                div()
                    .w(px(LIST_W))
                    .flex_none()
                    .bg(if wide { p.selected } else { p.side })
                    .border_r_1()
                    .border_b_1()
                    .border_color(p.line)
                    .child(name),
            )
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .min_h(px(ROW_H))
                    .px_8()
                    .border_b_1()
                    .border_color(p.line)
                    .child(cell),
            )
    }

    fn setup_head(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let guide = &self.setup.guide;
        let done = guide
            .machine
            .as_ref()
            .is_some_and(|m| m.first_open(guide.known(self.has_work())).is_none());
        let title = if done { "ork is set up" } else { "Set up ork" };
        let known = guide.known(self.has_work());
        let standing = |s: Standing| {
            let is = |step: &&Step| guide.standing(**step, known.has_work) == s;
            Step::ALL.iter().filter(is).count()
        };
        let story: SharedString = match (done, guide.wide(known.has_work)) {
            (true, _) if standing(Standing::Note) > 0 => {
                "Work goes on. The rows with an empty square have something that you should know.".into()
            }
            (true, _) => "Nothing is left to do here.".into(),
            // Who came this far has read it, and the step needs the room.
            (_, Some(Step::Git | Step::Repo | Step::Runner | Step::Work)) => {
                let left = standing(Standing::Open);
                format!("{} of {} steps are done.", Step::ALL.len() - left, Step::ALL.len()).into()
            }
            _ => {
                "ork takes a task for one of your repositories, lets Claude write the change and check it, and asks you when it needs a decision. Seven steps lead to the first task. Two of them use your Claude subscription: step 3 for one short answer, and step 6, which says how much before it starts.".into()
            }
        };
        let close = side_button("close-setup", "Close", &p)
            .tab_index(9)
            .mr(px(-8.))
            .child(mono(SMALL).pl_2().text_color(p.ink3).child("esc"))
            .on_click(cx.listener(|desk, _, window, cx| desk.close_setup(window, cx)));
        let left = div().h(px(ROW_H));
        let right = div()
            .pt_4()
            .pb_5()
            .child(
                div()
                    .flex()
                    .justify_between()
                    .child(
                        text(TITLE)
                            .line_height(px(28.))
                            .font_weight(FontWeight::SEMIBOLD)
                            .child(title),
                    )
                    .child(close),
            )
            .child(words(story).pt_1().text_color(p.ink2))
            .children(self.ork_line())
            .children(self.reading_line())
            .children(self.installing(cx));
        self.setup_row(left, right, false)
    }

    /// Which ork this is about, and whose.
    fn ork_line(&self) -> Option<Div> {
        let p = self.pal();
        let machine = self.setup.guide.machine.as_ref()?;
        let home = &self.setup.home;
        let version = machine.version.as_deref().unwrap_or("without a version");
        let ours = is_installed_by_us(machine.path.as_ref(), home);
        let whose = match ours {
            true => "It came with this window.".to_string(),
            false if machine.version.as_deref() == Some(VERSION) => {
                "It is yours, so this window does not change it.".into()
            }
            false => format!("It is yours, so this window ({VERSION}) does not change it."),
        };
        let path = machine.path.strip_prefix(&*home.to_string_lossy());
        let path = path.map_or(machine.path.clone(), |rest| format!("~{rest}"));
        let line = small_words(format!("ork {version} in {path}. {whose}"), &p);
        Some(line.pt_2().text_color(p.ink3))
    }

    fn reading_line(&self) -> Option<Div> {
        let p = self.pal();
        let guide = &self.setup.guide;
        let since = guide.reading.map(|at| at.elapsed().as_secs());
        let line = |s: String| Some(small_words(s, &p).pt_2());
        match (since, &guide.machine, &guide.trouble) {
            (Some(s), _, _) if s >= 5 => line(format!(
                "Looking at this machine for {s} s now. A program answers slowly; ork waits up to 2 minutes for all of them."
            )),
            (_, None, None) => line("Looking at this machine…".into()),
            (_, _, Some(Trouble::Missing)) if guide.package.is_some() => None,
            (_, _, Some(trouble)) => {
                let detail = trouble
                    .detail()
                    .map(|d| format!(" {d}"))
                    .unwrap_or_default();
                line(format!(
                    "{}. {}{detail}",
                    trouble.title(),
                    self.what_to_do(trouble)
                ))
            }
            _ => None,
        }
    }

    /// The same as the trouble says, but an ork that is too old gets its place and its owner.
    pub fn what_to_do(&self, trouble: &Trouble) -> String {
        let Some(found) = self
            .setup
            .found
            .as_ref()
            .filter(|_| *trouble == Trouble::OldOrk)
        else {
            return trouble.what_to_do();
        };
        format!(
            "{} is yours, so this window does not change it. Update it the way you installed it, for a checkout with git pull; docs/setup.md in it has the steps. This window has version {VERSION}.",
            found.display()
        )
    }

    /// What came of the installation of ork, when it needs somebody.
    fn installing(&self, cx: &mut Context<Self>) -> Option<Div> {
        let p = self.pal();
        let guide = &self.setup.guide;
        if guide.is_doing(Task::Install).is_some() {
            return Some(small_words("Copying ork into your home folder…", &p).pt_2());
        }
        let outcome = guide.outcome(Task::Install).filter(|o| !o.good)?;
        let page = div()
            .pt_5()
            .child(text(READ + 2.).line_height(px(26.)).child(outcome.text))
            .child(self.ork_words(&outcome.ork));
        let again = side_button("look", "Look again", &p).ml(px(-8.));
        let again = again.on_click(cx.listener(|desk, _, window, cx| {
            desk.setup.guide.hurry();
            desk.look_again(window, cx);
        }));
        if !outcome.is_other_ork() {
            let retry = main_button("install", "Try again", true, &p);
            return Some(page.child(div().pt_4().flex().child(
                retry.on_click(cx.listener(|desk, _, window, cx| desk.install(window, cx))),
            )));
        }
        let (command, known) = wrapper(&outcome.ork);
        let how = match known {
            true => {
                "Is that ork yours? Then use it here too. This line lets the window find it, and every terminal after your next login:"
            }
            false => {
                "Is that ork yours? Then use it here too. This line lets the window find it, and every terminal after your next login. Put the path of your ork.py into it:"
            }
        };
        let page = page
            .child(words(how).pt_4())
            .child(self.command("wrapper", &command, cx));
        let row = div().pt_4().flex().items_center().gap_2();
        if guide.asks_beside(Task::Install) {
            let yes =
                side_button("yes-install", "Yes, install a second ork", &p).border_color(p.ink3);
            let yes = yes.on_click(single(
                cx.listener(|desk, _, window, cx| desk.go_beside(window, cx)),
            ));
            let no =
                side_button("no-install", "No", &p).on_click(cx.listener(|desk, _, window, cx| {
                    desk.ask_beside(None, window, cx);
                }));
            let words = "Two orks would work on the same loops and can get in each other's way. The other one and its runner stay as they are.";
            let asked = question(words, yes, no).max_w(px(MAIN_W));
            return Some(page.child(div().pt_4().flex().child(asked)));
        }
        let anyway = side_button("anyway", "Install anyway…", &p).on_click(cx.listener(
            |desk, _, window, cx| {
                desk.ask_beside(Some(Task::Install), window, cx);
            },
        ));
        Some(page.child(row.child(again).child(anyway)))
    }

    /// What ork said, as it said it.
    pub fn ork_words(&self, said: &str) -> Div {
        let p = self.pal();
        let block = div().mt_2().pl_3().border_l_1().border_color(p.ink3);
        let lines = said
            .lines()
            .take(24)
            .map(|l| div().min_h(px(20.)).child(l.to_string()));
        match said.trim().is_empty() {
            true => div(),
            false => block
                .max_w(px(MAIN_W))
                .line_height(px(20.))
                .text_color(p.ink2)
                .children(lines),
        }
    }

    pub fn outcome_words(&self, task: Task) -> Option<Div> {
        let outcome: &Outcome = self.setup.guide.outcome(task)?;
        let said = (!outcome.good).then(|| self.ork_words(&outcome.ork));
        let line = strong(BASE)
            .line_height(px(20.))
            .max_w(px(MAIN_W))
            .child(outcome.text);
        Some(div().pt_4().child(line).children(said))
    }

    /// Lines for a terminal, with a button that copies them. This window never runs them.
    pub fn command(
        &self,
        id: impl Into<gpui_kit::ElementId>,
        lines: &str,
        cx: &mut Context<Self>,
    ) -> Div {
        let p = self.pal();
        let fresh = |(text, at): &(String, std::time::Instant)| {
            text == lines && at.elapsed() < std::time::Duration::from_secs(2)
        };
        let copied = self.copied.as_ref().is_some_and(fresh);
        let all = lines.to_string();
        let shown = lines.lines().map(|l| div().child(l.to_string()));
        div()
            .mt_2()
            .max_w(px(MAIN_W))
            .flex()
            .items_start()
            .gap_2()
            .pl_3()
            .pr_1()
            .py_1()
            .bg(p.side)
            .child(
                mono(BASE)
                    .flex_1()
                    .min_w_0()
                    .py(px(4.))
                    .line_height(px(20.))
                    .children(shown),
            )
            .child(
                side_button(id, if copied { "Copied" } else { "Copy" }, &p)
                    .on_click(cx.listener(move |desk, _, _, cx| desk.copy(&all, cx))),
            )
    }

    /// A line to write on, with its name above.
    pub fn line_field(
        &self,
        name: &'static str,
        field: &Entity<InputState>,
        off: bool,
        window: &Window,
        cx: &Context<Self>,
    ) -> Div {
        let p = self.pal();
        let typing = field
            .read(cx)
            .presentation()
            .focus_handle()
            .is_focused(window);
        div()
            .max_w(px(MAIN_W))
            .child(div().pt_3().pb_1().text_color(p.ink2).child(name))
            .child(
                div()
                    .bg(p.side)
                    .border_1()
                    .border_color(if typing { p.ink2 } else { p.line })
                    .px_1()
                    .map(|d| match off {
                        true => d.child(still(field.read(cx).value(), &p)),
                        false => d.child(
                            Input::new(field)
                                .aria_label(name)
                                .appearance(false)
                                .text_size(px(READ)),
                        ),
                    }),
            )
    }

    /// One line above everything, for what somebody should know or decide about ork itself.
    pub fn notice(&self, cx: &mut Context<Self>) -> Option<Div> {
        let p = self.pal();
        let guide = &self.setup.guide;
        let line = div()
            .flex_none()
            .min_h(px(ROW_H))
            .px_4()
            .py(px(5.))
            .flex()
            .items_center()
            .gap_2()
            .bg(p.side)
            .border_b_1()
            .border_color(p.line);
        let say = |s: String| div().min_w_0().flex_1().line_height(px(20.)).child(s);
        for (task, doing) in [
            (
                Task::Update,
                "Updating ork. Work that runs is not interrupted.",
            ),
            (
                Task::TurnOff,
                "Turning the runner off. Work that runs goes on to its end.",
            ),
        ] {
            if guide.is_doing(task).is_some() {
                return Some(line.text_color(p.ink2).child(say(doing.into())));
            }
            if let Some(outcome) = guide.outcome(task) {
                if guide.asks_beside(task) {
                    let yes = side_button("yes-update", "Yes, update", &p).border_color(p.ink3);
                    let yes = yes.on_click(single(
                        cx.listener(|desk, _, window, cx| desk.go_beside(window, cx)),
                    ));
                    let no = side_button("no-update", "No", &p).on_click(
                        cx.listener(|desk, _, window, cx| desk.ask_beside(None, window, cx)),
                    );
                    let words = format!(
                        "Only the ork of this window changes to {VERSION}. The other ork and its runner stay as they are. Update?"
                    );
                    return Some(line.child(question(words, yes, no)));
                }
                let anyway = outcome.is_other_ork().then(|| {
                    side_button("update-anyway", "Update anyway…", &p).on_click(cx.listener(
                        move |desk, _, window, cx| desk.ask_beside(Some(task), window, cx),
                    ))
                });
                let words = notice_words(outcome, task);
                let close = side_button("close-notice", "Close", &p);
                let close = close.on_click(cx.listener(move |desk, _, _, cx| {
                    desk.setup.guide.close_notice(task);
                    cx.notify();
                }));
                return Some(line.child(say(words)).children(anyway).child(close));
            }
        }
        let machine = guide.machine.as_ref()?;
        if machine.token.refused && !guide.open {
            let words = "Claude refuses the token of ork, so work waits until there is a new one.";
            let new = main_button("new-token", "Give ork a new token", true, &p);
            let new =
                new.on_click(cx.listener(|desk, _, window, cx| {
                    desk.show_setup(Some(Step::Token), window, cx)
                }));
            return Some(line.child(say(words.into()).text_color(p.you)).child(new));
        }
        let new = guide.update(&self.setup.home)?;
        let words = update_words(new, machine);
        let update = side_button("update", "Update ork", &p).border_color(p.ink3);
        let update = update.on_click(single(
            cx.listener(|desk, _, window, cx| desk.update_ork(window, cx)),
        ));
        Some(line.child(say(words)).child(update))
    }
}

/// What came of an action on ork itself, in one line. Of an update that worked only the end counts.
fn notice_words(outcome: &Outcome, task: Task) -> String {
    // Some lines of ork end with a full stop and some do not.
    let mut lines = outcome.ork.lines().map(|l| l.trim().trim_end_matches('.'));
    let text = outcome.text.trim_end_matches(['.', ':']);
    match (outcome.good, task) {
        (true, Task::Update) => match lines.next_back() {
            Some(last) => format!("{text}. {last}."),
            None => format!("{text}."),
        },
        _ => match lines.collect::<Vec<_>>().join("; ") {
            said if said.is_empty() => format!("{text}."),
            said => format!("{text}: {said}."),
        },
    }
}

fn update_words(new: &str, machine: &Machine) -> String {
    let old = machine.version.as_deref().unwrap_or_default();
    let runner = match machine.runner.on && machine.runner.other.is_none() {
        true => " Steps that run go on to their end, and the runner starts again with the new one.",
        false => "",
    };
    format!("This window brings ork {new}; {old} is in use.{runner}")
}

/// The double bar at the end of a piece, as the score shows it for finished work.
fn done_mark(p: &Palette) -> Div {
    let bar = |w: f32| div().w(px(w)).h(px(12.)).bg(p.ink3);
    div().flex().gap(px(2.)).child(bar(1.)).child(bar(3.))
}

/// The line that makes `ork` a command, for the ork.py that ork named, and whether it named one.
fn wrapper(said: &str) -> (String, bool) {
    let trim = |w: &str| w.trim_end_matches(['.', ',', ';', ':']).to_string();
    let odd = |c: char| c.is_whitespace() || "'\"\\$`%".contains(c);
    let mut paths = said.split_whitespace().map(trim);
    let found = paths.find(|w| w.starts_with('/') && w.ends_with("ork.py") && !w.contains(odd));
    let path = found.clone().unwrap_or("/path/to/ork.py".into());
    let line = format!(
        "mkdir -p ~/.local/bin && printf '#!/bin/sh\\nexec python3 {path} \"$@\"\\n' > ~/.local/bin/ork && chmod +x ~/.local/bin/ork"
    );
    (line, found.is_some())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::done;

    #[test]
    fn the_wrapper_names_the_ork_that_was_found() {
        let said = "/home/ada/.config/systemd/user/ork-loop-runner.service starts another ork, /home/ada/src/cli/ork.py. To go on";
        let (line, known) = wrapper(said);
        assert!(known && line.contains("exec python3 /home/ada/src/cli/ork.py \"$@\""));
        let (line, known) =
            wrapper("another ork made /home/ada/x/ork.db; two orks must not work on one database.");
        assert!(!known && line.contains("/path/to/ork.py"));
        assert!(!wrapper("ork: /tmp/$(id)/ork.py").1);
    }

    #[test]
    fn a_notice_is_one_sentence_with_the_words_of_ork() {
        let outcome = |good, text, ork: &str| Outcome {
            good,
            text,
            ork: ork.into(),
            refused: false,
        };
        let done = outcome(
            true,
            "ork is updated.",
            "wrote /x\nork 0.9.1 is installed; the runner runs it",
        );
        assert_eq!(
            notice_words(&done, Task::Update),
            "ork is updated. ork 0.9.1 is installed; the runner runs it."
        );
        let bad = outcome(
            false,
            "The update did not work.",
            "The old version runs again. The reason stands in `journalctl`.",
        );
        let told = notice_words(&bad, Task::Update);
        assert_eq!(
            told,
            "The update did not work: The old version runs again. The reason stands in `journalctl`."
        );
        let off = outcome(
            true,
            "ork has done this:",
            "the runner is off\nrounds go on",
        );
        let told = notice_words(&off, Task::TurnOff);
        assert_eq!(told, "ork has done this: the runner is off; rounds go on.");
    }

    #[test]
    fn an_update_says_what_happens_to_running_work() {
        let mut machine = done();
        assert!(update_words("9.0.0", &machine).contains("go on to their end"));
        machine.runner.other = Some("/src/ork.py".into());
        assert!(
            !update_words("9.0.0", &machine).contains("starts again"),
            "not that runner"
        );
        machine.runner.on = false;
        assert!(update_words("9.0.0", &machine).ends_with("0.9.0 is in use."));
    }
}
