//! What each step of the setup says and offers.

use gpui_kit::component::input::Input;
use gpui_kit::component::input::InputContentType;
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Window, div, px};

use std::path::Path;

use crate::desk::Desk;
use crate::detail::{MAIN_W, single};
use crate::format;
use crate::guide::Task;
use crate::lack::gb;
use crate::machine::{Budget, Machine, Need, Repo, Runner, Standing, Step};
use crate::model::Least;
use crate::ork::{self, in_terminal};
use crate::setup_page::{main_button, side_button, small_words, still, words};
use crate::theme::{BASE, READ, mono, text};
use crate::wire::setup as wire;

/// The one-time code has to be read from here and typed elsewhere.
const CODE: f32 = 34.;
/// So many lines of a running command are in sight.
const LINES: usize = 14;

impl Desk {
    /// A step with nothing to do, as one line.
    pub fn done_line(&self, step: Step, standing: Standing, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let Some(machine) = &self.setup.guide.machine else {
            return div();
        };
        let line = done_words(step, machine);
        let button = match step {
            Step::System | Step::Claude if standing == Standing::Note => Some("Show"),
            Step::Token if standing == Standing::Note => Some("Give one"),
            Step::Token => Some("Replace"),
            Step::Git if !machine.github.login => Some("Log in"),
            Step::Repo => Some("Add another"),
            _ => None,
        };
        let idle = self.setup.guide.doing.is_none();
        let button = button.filter(|_| idle).map(|name| {
            side_button(format!("open-{}", step.name()), name, &p)
                // After everything in the open step.
                .tab_index(1)
                .mr(px(-8.))
                .on_click(cx.listener(move |desk, _, window, cx| {
                    for task in [Task::Token, Task::Login, Task::Repo] {
                        desk.setup.guide.forget(task);
                    }
                    desk.show_setup(Some(step), window, cx)
                }))
        });
        div()
            .h(px(40.))
            .flex()
            .items_center()
            .gap_2()
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .truncate()
                    .text_color(if standing == Standing::Note {
                        p.ink
                    } else {
                        p.ink2
                    })
                    .child(line),
            )
            .children(button)
    }

    pub fn wide_step(&self, step: Step, window: &Window, cx: &mut Context<Self>) -> Div {
        let Some(machine) = &self.setup.guide.machine else {
            return div();
        };
        let page = div().pt(px(9.)).pb_6();
        match step {
            Step::System => self.system(page, machine, cx),
            Step::Claude => self.claude(page, machine, cx),
            Step::Token => self.token(page, machine, window, cx),
            Step::Git => self.git(page, machine, cx),
            Step::Repo => self.repo(page, window, cx),
            Step::Runner => self.runner(page, machine, cx),
            Step::Work => self.first_work(page, machine, cx),
        }
    }

    /// After commands for a terminal. The window looks by itself when it gets the focus.
    fn look_row(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let look = side_button("look", "Look again", &p).ml(px(-9.));
        let look = look.on_click(cx.listener(|desk, _, window, cx| {
            desk.setup.guide.hurry();
            desk.look_again(window, cx);
        }));
        let hint = match self.setup.guide.reading {
            Some(_) => "Looking…",
            None => "This window looks by itself when you come back to it.",
        };
        div()
            .pt_4()
            .flex()
            .items_center()
            .gap_2()
            .child(look)
            .child(div().text_color(p.ink3).child(hint))
    }

    fn system(&self, page: Div, machine: &Machine, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let missing = machine.missing();
        let lines = missing.iter().map(|need| {
            let (name, detail) = need_words(need);
            let detail = div().min_w_0().text_color(p.ink3).child(detail.to_string());
            div()
                .flex()
                .gap_3()
                .child(div().flex_none().max_w(px(240.)).child(name.to_string()))
                .child(detail)
        });
        let first = match missing.iter().all(|n| n.is_room()) {
            true => {
                "The packages are there. But work waits when the machine is short of room, and it is now:"
            }
            false => {
                "ork lets Claude work in a sandbox, so that it cannot touch the rest of your files. Linux has the tools for this, but something is missing here:"
            }
        };
        let page = page.child(words(first)).child(
            div()
                .pt_2()
                .max_w(px(MAIN_W))
                .line_height(px(20.))
                .children(lines),
        );
        let page = match fixes(&missing) {
            fixes if fixes.is_empty() => page,
            fixes => {
                let page = page.child(words(how_to_run(&fixes)).pt_4());
                let blocks = fixes.iter().enumerate();
                let blocks = blocks.map(|(i, fix)| self.command(("fix", i), fix, cx));
                page.children(blocks.collect::<Vec<_>>())
            }
        };
        let open = self.setup.guide.standing(Step::System, self.has_work()) == Standing::Open;
        let on = match open {
            true => side_button("go-on", "Go on all the same", &p)
                .on_click(cx.listener(|desk, _, window, cx| desk.go_without_the_rest(window, cx))),
            false => self.back_button(cx),
        };
        let page = page.child(self.look_row(cx).child(on));
        page.when(open, |d| {
            d.child(small_words(all_the_same(machine.runner.check), &p).pt_3())
        })
    }

    fn claude(&self, page: Div, machine: &Machine, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let need = machine.need("claude");
        let fix = need.and_then(|n| n.fix.clone()).unwrap_or_default();
        let page = page.child(words(
            "Claude Code is the program of Anthropic that does the work for ork. You need a Claude subscription for it. Run this in a terminal; it installs it for you alone, without a password:",
        ));
        page.when(!fix.is_empty(), |d| {
            d.child(self.command("fix-claude", &fix, cx))
        })
        .child(
            small_words(
                "Is it there already? Then it is in a folder where ork does not look:",
                &p,
            )
            .pt_4(),
        )
        .child(self.ork_words(need.map_or("", |n| &n.text)))
        .child(self.look_row(cx))
    }

    fn token(&self, page: Div, machine: &Machine, window: &Window, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let guide = &self.setup.guide;
        let doing = guide.is_doing(Task::Token);
        let first = match (machine.token.refused, machine.token.set) {
            (true, _) => {
                "Claude refuses the token that ork has, so work waits. A token is valid for a year; after that, or when you take it back, ork needs a new one. Run this in a terminal:"
            }
            (_, true) => {
                "ork has a token. To put another one in its place, run this in a terminal:"
            }
            _ => {
                "ork works while you are away, so it needs a token of your Claude subscription. Run this in a terminal. It opens your browser and then prints the token, once:"
            }
        };
        let why = machine.token.text.clone().filter(|_| !machine.token.set);
        let page = page
            .child(words(first))
            .children(why.map(|w| self.ork_words(&w)))
            .child(self.command("setup-token", &setup_token(machine, &self.setup.home), cx));
        let Some(field) = &self.setup.token else {
            return page;
        };
        let empty = field.read(cx).value().trim().is_empty();
        let typing = field
            .read(cx)
            .presentation()
            .focus_handle()
            .is_focused(window);
        let frame = div()
            .max_w(px(MAIN_W))
            .bg(p.side)
            .border_1()
            .border_color(if typing { p.ink2 } else { p.line })
            .px_1()
            .map(|d| match doing {
                // As many dots for every token.
                Some(_) => d.child(still("•".repeat(24), &p)),
                None => d.child(
                    Input::new(field)
                        .aria_label("Claude token")
                        .content_type(InputContentType::Password)
                        .appearance(false)
                        .text_size(px(READ)),
                ),
            });
        let row = div().pt_3().flex().items_center().gap_2();
        let row = match doing {
            Some(doing) => row
                .child(self.busy("Asking Claude for one short answer", doing.since))
                .child(self.cancel_button(cx)),
            None => row
                .child(
                    main_button("try-token", "Try it and keep it", !empty, &p)
                        .on_click(cx.listener(|desk, _, window, cx| desk.try_token(window, cx))),
                )
                .children(machine.token.set.then(|| self.back_button(cx))),
        };
        page.child(div().pt_4().pb_1().text_color(p.ink2).child("Paste the token here"))
            .child(frame)
            .child(row)
            .children(self.outcome_words(Task::Token))
            .child(
                small_words(
                    "ork asks Claude for one very short answer to see that the token works. Then it keeps it in a file that only you can read, and this window does not show it again. Your clipboard still has it: copy something else afterwards, and clear the history of the clipboard if your desktop keeps one.",
                    &p,
                )
                .pt_4(),
            )
    }

    fn git(&self, page: Div, machine: &Machine, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let guide = &self.setup.guide;
        if machine.no_identity() && machine.first_ready().is_none() {
            let fix = machine.need("identity").and_then(|n| n.fix.clone());
            return page
                .child(words(
                    "Every change that ork makes in git carries your name and mail, and git does not know them yet. Run these in a terminal, with your own:",
                ))
                .child(self.command("fix-name", &fix.unwrap_or_default(), cx))
                .child(self.look_row(cx));
        }
        if let Some(doing) = guide.is_doing(Task::Login) {
            let Some(code) = &doing.code else {
                let row = div().flex().items_center().gap_2();
                let busy = self.busy("Asking GitHub for a code", doing.since);
                return page.child(row.child(busy).child(self.cancel_button(cx)));
            };
            let open = main_button("open-github", "Copy and open GitHub", true, &p);
            let open = open.on_click(cx.listener(|desk, _, _, cx| desk.open_github(cx)));
            return page
                .child(words("Enter this code on GitHub:"))
                .child(
                    mono(CODE)
                        .line_height(px(52.))
                        .py_2()
                        .child(code.clone()),
                )
                .child(
                    div()
                        .flex()
                        .items_center()
                        .gap_2()
                        .child(open)
                        .child(self.cancel_button(cx)),
                )
                .child(
                    small_words(
                        format!("The page is {}. This window goes on by itself when GitHub has your yes.", wire::DEVICE_PAGE),
                        &p,
                    )
                    .pt_4(),
                );
        }
        let gh = &machine.github;
        let page = page.child(words(
            "With GitHub, ork hands in each change as a pull request in your name and merges it when its checks are green. Without GitHub, it merges on this machine, and you push when you want; for a repository on Gitea, it makes the pull request there.",
        ));
        let without = (!guide.memory.no_github && machine.first_ready().is_none()).then(|| {
            side_button("no-github", "Go on without GitHub", &p)
                .on_click(cx.listener(|desk, _, window, cx| desk.go_without_github(window, cx)))
        });
        let without = without.or_else(|| Some(self.back_button(cx)));
        if !gh.gh {
            let fix = gh.fix.clone().unwrap_or_default();
            let page = page.child(
                words("For GitHub, ork needs its program gh, which is not installed:").pt_4(),
            );
            return page
                .when(!fix.is_empty(), |d| {
                    d.child(self.command("fix-gh", &fix, cx))
                })
                .child(self.look_row(cx).children(without));
        }
        let row = div().pt_4().flex().items_center().gap_2();
        let log_in = main_button("log-in", "Log in to GitHub", true, &p);
        let log_in = log_in.on_click(cx.listener(|desk, _, window, cx| desk.log_in(window, cx)));
        page.child(
            small_words(
                "The login also changes ~/.gitconfig: git then uses it for every https address of github.com, in place of what is set there for that now. Addresses with ssh stay as they are.",
                &p,
            )
            .pt_3(),
        )
        .child(row.child(log_in).children(without))
        .children(self.outcome_words(Task::Login))
    }

    fn repo(&self, page: Div, window: &Window, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let setup = &self.setup;
        let doing = setup.guide.is_doing(Task::Repo);
        let off = doing.is_some();
        let choose = side_button("choose", "Choose…", &p)
            .on_click(cx.listener(|desk, _, window, cx| desk.choose_folder(window, cx)));
        let folder = self.line_field("Folder of a git repository", &setup.folder, off, window, cx);
        let folder = div()
            .max_w(px(MAIN_W))
            .flex()
            .items_end()
            .gap_2()
            .child(folder.flex_1().min_w_0())
            .children((!off).then_some(choose));
        let no_chooser = setup.no_chooser.then(|| {
            small_words(
                "This desktop gave no window to choose a folder. Write its path.",
                &p,
            )
            .pt_1()
        });
        let ready = {
            let wish = self.wish(cx);
            !wish.folder.trim().is_empty() && !wish.suite.trim().is_empty()
        };
        let row = div().pt_4().flex().items_center().gap_2();
        let row = match doing {
            Some(doing) => {
                let what = match doing.is_testing() {
                    true => "Running your tests in a fresh copy",
                    false => "Telling ork about the folder",
                };
                row.child(self.busy(what, doing.since))
                    .child(self.cancel_button(cx))
            }
            None => row
                .child(
                    main_button("make-repo", "Run the tests once", ready, &p)
                        .on_click(cx.listener(|desk, _, window, cx| desk.make_repo(window, cx))),
                )
                .children(self.is_another().then(|| self.back_button(cx))),
        };
        page.child(words(
            "ork accepts a change only when your tests pass. So it needs a repository with tests that pass today, and the command that runs them.",
        ))
                .children(self.outcome_words(Task::Repo))
        .child(folder)
        .children(no_chooser)
        .child(self.line_field("Command that runs the tests", &setup.suite, off, window, cx))
        .child(self.line_field(
            "Command that prepares a fresh copy, if one is needed",
            &setup.prepare,
            off,
            window,
            cx,
        ))
        .child(
            small_words(
                "ork works in fresh copies of the repository. What git does not track, such as node_modules or .venv, is missing there until this command makes it.",
                &p,
            )
            .pt_1(),
        )
        .child(
            words("The button runs both commands on your machine without a sandbox, as you would in a terminal. Use a repository whose code you trust.")
                .pt_4(),
        )
                .child(row)
    }

    /// Whether the repository step is only open for one more.
    fn is_another(&self) -> bool {
        let machine = self.setup.guide.machine.as_ref();
        machine.is_some_and(|m| m.first_ready().is_some())
    }

    fn runner(&self, page: Div, machine: &Machine, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let guide = &self.setup.guide;
        let runner = &machine.runner;
        if let Some(doing) = guide.is_doing(Task::TurnOn) {
            let from = doing.lines.len().saturating_sub(LINES);
            let lines = doing.lines[from..].iter().map(|l| div().child(l.clone()));
            return page
                .child(self.busy("Turning the runner on", doing.since))
                .child(
                    mono(12.)
                        .pt_2()
                        .line_height(px(19.))
                        .text_color(p.ink2)
                        .children(lines),
                )
                .child(small_words("This goes on also when you close the window.", &p).pt_3());
        }
        if let Some(doing) = guide.is_doing(Task::TurnOff) {
            return page.child(self.busy("Turning the runner off", doing.since));
        }
        if let Some(other) = &runner.other {
            let unit = self.setup.other_unit.as_deref();
            return page
                .child(words("The runner that is installed here belongs to another ork:"))
                .child(self.ork_words(other))
                .child(
                    words("Two runners must not work on the same loops, so this window does not touch it. Turn it on with that ork.")
                        .pt_4(),
                )
                .child(words(leave_runner(unit)).pt_3())
                .children(unit.map(|u| self.command("remove-runner", &remove_runner(u), cx)))
                .child(self.look_row(cx));
        }
        let failed =
            (!runner.failed.is_empty() && guide.outcome(Task::TurnOn).is_none()).then(|| {
                let names = runner.failed.join(", ");
                small_words(format!("The last test of the sandbox failed: {names}."), &p).pt_3()
            });
        let name = if runner.check {
            "Turn it on"
        } else {
            "Test the sandbox and turn it on"
        };
        let on = main_button("turn-on", name, true, &p).on_click(single(
            cx.listener(|desk, _, window, cx| desk.turn_runner(true, window, cx)),
        ));
        let least = self.feed.day.as_ref().and_then(|d| d.least);
        page.child(words(
            "The runner is the part of ork that does the work, in the background.",
        ))
        .children(
            runner_words(machine, least)
                .into_iter()
                .map(|s| words(s).pt_3()),
        )
        .children(failed)
        .child(div().pt_4().flex().child(on))
        .children(self.outcome_words(Task::TurnOn))
        .child(
            small_words(
                "To turn it off again: Ctrl+K, then “Turn the runner off”.",
                &p,
            )
            .pt_4(),
        )
    }

    fn first_work(&self, page: Div, machine: &Machine, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let Some(repo) = machine.first_ready() else {
            return page;
        };
        let found = self.setup.found.clone().unwrap_or_default();
        let ork = in_terminal(&found, ork::env);
        let lines = wire::first_work(repo, &ork).join("\n");
        let first = match repo.uses_github() {
            true => format!(
                "All is ready. Choose a small open issue of {} that you wrote, and give ork its number in a terminal:",
                repo.job
            ),
            false => format!(
                "All is ready. Say in a terminal what ork should change in {}, and name a command that succeeds only when it is done:",
                repo.job
            ),
        };
        let then = what_ork_does(repo);
        let limit = match machine.budget.task {
            Some(usd) => format!(" It stops when this has cost {}.", format::limit(usd)),
            None => String::new(),
        };
        page.child(words(first))
            .child(self.command("first-work", &lines, cx))
            .child(words(format!("{then}{limit}")).pt_4())
            .child(small_words("This window shows the work as soon as ork has it.", &p).pt_3())
    }

    fn busy(&self, what: &'static str, since: std::time::Instant) -> Div {
        let took = since.elapsed().as_secs_f64();
        let time = if took < 2. {
            "…".into()
        } else {
            format!(", {}", format::ticking(took))
        };
        text(BASE)
            .h(px(30.))
            .flex()
            .items_center()
            .child(format!("{what}{time}"))
    }

    fn cancel_button(&self, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let p = self.pal();
        let stopping = self.setup.guide.doing.as_ref().is_some_and(|d| d.stopping);
        let name = if stopping { "Stopping…" } else { "Cancel" };
        side_button("cancel-setup", name, &p)
            .on_click(cx.listener(|desk, _, _, cx| desk.stop_setup(cx)))
    }

    /// Leaves a step that is done already and was only opened again.
    fn back_button(&self, cx: &mut Context<Self>) -> gpui_kit::Stateful<Div> {
        let p = self.pal();
        side_button("leave-step", "Leave it as it is", &p).on_click(cx.listener(
            |desk, _, window, cx| {
                desk.setup.guide.chosen = None;
                desk.settle_setup(window, cx);
                cx.notify();
            },
        ))
    }
}

/// What follows the first work, for each place where finished work can go.
fn what_ork_does(repo: &Repo) -> &'static str {
    match repo.landing.as_deref() {
        Some("pr") => {
            "ork writes the change and its test, opens a pull request, and merges it when your tests and its checks pass. It asks you here when something is unclear."
        }
        Some("gitea") => {
            "ork writes the change, opens a pull request on Gitea, and merges it when your tests, that command and the checks there pass. It asks you here when something is unclear."
        }
        _ => {
            "ork writes the change, and merges it into your checkout when your tests and that command pass. It asks you here when something is unclear."
        }
    }
}

/// What to do with a runner of another ork that nobody needs. Only with a name for its unit can a
/// command follow: a wrong name would remove the runner of this ork.
fn leave_runner(unit: Option<&str>) -> &'static str {
    match unit {
        Some(_) => {
            "Or, if you do not need that one any more, this stops its runner and then removes it:"
        }
        None => {
            "Or, if you do not need that one any more, stop and disable its systemd service first, and delete its unit file only after that. The file is in ~/.config/systemd/user, its name ends with loop-runner.service, and its line ExecStart names the ork above. Look at that line first: another file there can belong to the ork of this window."
        }
    }
}

/// Stops the runner before its file goes: without the file it would go on, and nothing could name it.
/// Not with `ork service off`, which older orks do not have.
fn remove_runner(unit: &str) -> String {
    format!(
        "systemctl --user disable --now {unit} && rm ~/.config/systemd/user/{unit} && systemctl --user daemon-reload"
    )
}

/// With the path of the claude that ork found. The bare name fails right after Claude Code was
/// installed: its folder is new, and terminals have it on their PATH only after the next login.
fn setup_token(machine: &Machine, home: &Path) -> String {
    let found = machine.need("claude").filter(|n| n.ok);
    let path = found
        .map(|n| Path::new(n.text.trim()))
        .filter(|p| p.is_absolute());
    let claude = path.map_or("claude".into(), |p| ork::path_in_terminal(p, home));
    format!("{claude} setup-token")
}

/// What is missing, for a person, and what ork says about it. A row that this window does not know
/// has only the name that ork gives it.
fn need_words(need: &Need) -> (&str, &str) {
    let name = match need.id.as_str() {
        "userns" => "The right to make a sandbox",
        "bwrap" => "bubblewrap",
        "systemd" => "systemd for your user",
        "memory" => "Free memory",
        "disk" => "Free disk space",
        other => other,
    };
    (name, &need.text)
}

/// What going on without a need means. ork tests the sandbox once, not each time the runner is turned on.
fn all_the_same(tested: bool) -> &'static str {
    match tested {
        true => {
            "Without these, work can fail. The sandbox has passed its test before, so ork does not test it again when the runner is turned on."
        }
        false => {
            "Without these, ork may not be able to work here. If you go on, the test of the sandbox before the runner starts shows more."
        }
    }
}

fn how_to_run(fixes: &[String]) -> &'static str {
    match fixes.iter().any(|f| f.contains("sudo ")) {
        true => "Run this in a terminal. It asks for your password:",
        false => "Run this in a terminal:",
    }
}

/// The commands for all that is missing, each once.
fn fixes(missing: &[&Need]) -> Vec<String> {
    let mut all: Vec<String> = vec![];
    for fix in missing.iter().filter_map(|n| n.fix.as_ref()) {
        if !all.contains(fix) {
            all.push(fix.clone());
        }
    }
    all
}

fn done_words(step: Step, machine: &Machine) -> String {
    match step {
        Step::System => match machine.missing().as_slice() {
            [] => "All there.".into(),
            missing if missing.iter().all(|n| n.is_room()) => {
                let texts: Vec<_> = missing.iter().map(|n| n.text.as_str()).collect();
                format!("The packages are there, but: {}", texts.join("; "))
            }
            missing => {
                let texts: Vec<_> = missing.iter().map(|n| n.text.as_str()).collect();
                let begin = match machine.works() {
                    true => "Work goes on here, but",
                    false => "You went on without all of it",
                };
                format!("{begin}: {}", texts.join("; "))
            }
        },
        Step::Claude => match machine.need("claude") {
            Some(need) if !need.ok => format!("The runner is on, but: {}", need.text),
            Some(need) => format!("Installed: {}", need.text),
            None => "Installed.".into(),
        },
        Step::Token => match machine.token.since {
            Some(since) => format!("There since {}.", format::date(since)),
            None => "The runner is on, but there is no token.".into(),
        },
        Step::Git => git_words(machine),
        Step::Repo => {
            let ready: Vec<_> = machine.repos.iter().filter(|r| r.ready).collect();
            let more = ready.len().saturating_sub(1);
            match ready.first() {
                Some(_) if more > 0 => format!("{} are ready.", format::count(more + 1, "repository", "repositories")),
                Some(repo) => format!("{} is ready: {}.", repo.job, repo.end()),
                None => String::new(),
            }
        }
        Step::Runner => match (&machine.runner.other, machine.runner.check) {
            (Some(other), _) => format!("On, started by another ork: {other}"),
            (None, true) => "On, also while you are logged out. Ctrl+K has “Turn the runner off”.".into(),
            (None, false) => "On. Claude Code has changed, so ork tests its sandbox again before it starts new work.".into(),
        },
        Step::Work => "ork has work.".into(),
    }
}

fn git_words(machine: &Machine) -> String {
    let needs = machine.repos.iter().find(|r| r.ready && r.uses_github());
    let github = match (machine.github.login, needs) {
        (true, _) => "Logged in to GitHub.".to_string(),
        (false, Some(repo)) => {
            return format!(
                "{} needs GitHub, but gh is not logged in, or GitHub does not answer.",
                repo.job
            );
        }
        (false, None) => {
            let mut ready = machine.repos.iter().filter(|r| r.ready).peekable();
            match ready.peek().is_some() && !ready.any(|r| r.landing.as_deref() == Some("gitea")) {
                true => "Without GitHub: finished work is merged on this machine.".into(),
                false => "Without GitHub.".into(),
            }
        }
    };
    match machine.need("identity") {
        Some(need) if need.ok => format!("{}. {github}", need.text),
        Some(_) => format!("The name is set in the repository. {github}"),
        None => github,
    }
}

/// What the button of the runner costs and does, in the numbers of this ork.
fn runner_words(machine: &Machine, least: Option<Least>) -> Vec<String> {
    let Runner {
        check,
        check_rounds,
        check_round_usd,
        ..
    } = machine.runner;
    let test = match check {
        true => "The sandbox has passed its test already.".into(),
        false => format!(
            "First ork tests the sandbox with {check_rounds} short sessions of Claude Haiku. That takes a few minutes and costs at most {}. If the test fails, the runner stays off.",
            format::limit(check_rounds as f64 * check_round_usd)
        ),
    };
    let waits = match machine.queued {
        0 => "Nothing waits now, so nothing more is spent until you give it work.".into(),
        1 => "1 task waits now and starts at once.".into(),
        n => format!("{n} tasks wait now and start at once."),
    };
    let then = format!(
        "{} runner starts waiting work by itself, also while you are logged out, until you turn it off. {waits}",
        if check { "The" } else { "Then the" }
    );
    vec![test, then, limits(&machine.budget)]
        .into_iter()
        .chain(room_words(machine, least))
        .collect()
}

/// What the machine has to have free. An ork that does not say its limits does not say either why a
/// queued work does not start, so then there are the numbers that ork begins with, and no promise.
fn room_words(machine: &Machine, least: Option<Least>) -> Option<String> {
    let rule = match least {
        None => Some("ork begins each step only while the machine has 6 GB of memory and 20 GB of disk free, unless you set that otherwise. Until then the work waits.".to_string()),
        Some(least) => {
            let part = |size: Option<f64>, of: &str| size.map(|s| format!("{} of {of}", gb(s)));
            let parts = [part(least.memory, "memory"), part(least.disk, "disk")];
            match parts.into_iter().flatten().collect::<Vec<_>>().join(" and ") {
                all if all.is_empty() => None,
                all => Some(format!("ork begins each step only while the machine has {all} free. Until then the work waits, and this window says so.")),
            }
        }
    };
    let short = machine.needs.iter().filter(|n| n.is_room() && !n.ok);
    let short: Vec<_> = short.map(|n| n.text.trim_end_matches('.')).collect();
    let now = (!short.is_empty()).then(|| format!("Now: {}.", short.join("; ")));
    let all: Vec<_> = rule.into_iter().chain(now).collect();
    (!all.is_empty()).then(|| all.join(" "))
}

fn limits(budget: &Budget) -> String {
    let part = |usd: Option<f64>, of: &str| match usd {
        Some(usd) => format!("{} for {of}", format::limit(usd)),
        None => format!("no limit for {of}"),
    };
    format!(
        "ork stops at these limits: {}, {}, {}. It counts at the prices of Anthropic's API; the work itself runs on your subscription.",
        part(budget.session, "one session"),
        part(budget.task, "one task"),
        part(budget.day, "a day")
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::{done, new};

    #[test]
    fn the_runner_says_what_it_costs_in_the_numbers_of_ork() {
        let mut machine = new();
        let text = |m: &Machine| runner_words(m, None).join(" ");
        let told = text(&machine);
        for part in [
            "10 short sessions",
            "at most $5.",
            "Nothing waits",
            "$5 for one session",
            "$20 for one task",
            "no limit for a day",
        ] {
            assert!(told.contains(part), "{part}: {told}");
        }
        machine.runner.check_rounds = 3;
        machine.budget.day = Some(12.5);
        machine.queued = 2;
        let told = text(&machine);
        assert!(told.contains("at most $1.50") && told.contains("$12.50 for a day"));
        assert!(told.contains("2 tasks wait now and start at once"));
        let told = text(&done());
        assert!(told.contains("passed its test already") && !told.contains("Haiku"));
    }

    #[test]
    fn one_command_for_all_packages_is_shown_once() {
        let mut machine = new();
        for id in ["git", "bwrap"] {
            let need = machine.needs.iter_mut().find(|n| n.id == id).unwrap();
            need.ok = false;
            need.fix = Some("sudo apt install git bubblewrap socat gh curl".into());
        }
        assert_eq!(fixes(&machine.missing()).len(), 1);
        assert_eq!(fixes(&new().missing()).len(), 2);
    }

    #[test]
    fn done_lines_say_the_mixed_states() {
        let mut m = done();
        assert!(done_words(Step::Runner, &m).starts_with("On, also"));
        m.runner.check = false;
        assert!(done_words(Step::Runner, &m).contains("Claude Code has changed"));
        assert!(done_words(Step::Git, &m).contains("Logged in"));
        m.github.login = false;
        assert!(done_words(Step::Git, &m).starts_with("myapp needs GitHub"));
        m.repos[0].landing = Some("local".into());
        m.needs.iter_mut().find(|n| n.id == "identity").unwrap().ok = false;
        let told = done_words(Step::Git, &m);
        assert!(told.starts_with("The name is set in the repository. Without GitHub"));
        assert!(done_words(Step::Token, &m).starts_with("There since "));
    }

    #[test]
    fn finished_work_of_a_gitea_job_is_not_said_to_be_merged_here() {
        let mut m = done();
        m.github.login = false;
        m.repos[0].landing = Some("local".into());
        assert!(what_ork_does(&m.repos[0]).contains("into your checkout"));
        assert!(done_words(Step::Git, &m).ends_with("finished work is merged on this machine."));
        m.repos[0].landing = Some("gitea".into());
        let told = what_ork_does(&m.repos[0]);
        assert!(told.contains("pull request on Gitea") && !told.contains("checkout"));
        assert!(done_words(Step::Git, &m).ends_with(" Without GitHub."));
        m.repos.clear();
        assert!(
            done_words(Step::Git, &m).ends_with(" Without GitHub."),
            "not known yet"
        );
    }

    #[test]
    fn the_token_command_has_the_path_that_ork_found() {
        let mut m = done();
        let home = Path::new("/home/ada");
        let mut at = |ok, text: &str| {
            let need = m.needs.iter_mut().find(|n| n.id == "claude").unwrap();
            (need.ok, need.text) = (ok, text.into());
            setup_token(&m, home)
        };
        assert_eq!(
            at(true, "/home/ada/.local/bin/claude"),
            "~/.local/bin/claude setup-token"
        );
        assert_eq!(
            at(true, "/opt/my claude/claude"),
            "'/opt/my claude/claude' setup-token"
        );
        assert_eq!(at(false, "claude is not on /x"), "claude setup-token");
    }

    #[test]
    fn a_row_that_the_window_does_not_know_has_its_name_text_and_command() {
        let row = |id: &str, text: &str, fix: Option<&str>| Need {
            id: id.into(),
            ok: false,
            text: text.into(),
            fix: fix.map(Into::into),
        };
        let curl = row("curl", "curl is not on PATH", Some("sudo apt install curl"));
        assert_eq!(need_words(&curl), ("curl", "curl is not on PATH"));
        let mut m = done();
        m.needs.push(curl);
        assert_eq!(m.missing().len(), 1);
        assert_eq!(fixes(&m.missing()), ["sudo apt install curl"]);
        assert!(done_words(Step::System, &m).contains("curl is not on PATH"));
        assert!(how_to_run(&fixes(&m.missing())).contains("password"));
        assert!(!how_to_run(&["ork clean".into()]).contains("password"));

        let mut m = done();
        m.needs
            .push(row("memory", "3.1 GB free, ork needs 6 GB", None));
        m.needs
            .push(row("disk", "9 GB free, ork needs 20 GB", None));
        let words = done_words(Step::System, &m);
        assert!(words.starts_with("The packages are there, but: 3.1 GB free"));
        let said = runner_words(&m, None).pop().unwrap();
        assert!(said.contains("6 GB of memory and 20 GB of disk"));
        assert!(said.ends_with("Now: 3.1 GB free, ork needs 6 GB; 9 GB free, ork needs 20 GB."));
        let rule = |least| room_words(&done(), least).unwrap();
        assert!(rule(None).ends_with("the work waits."));
        let least = |memory, disk| Some(Least { memory, disk });
        let said = rule(least(Some(3.5), Some(20.)));
        assert!(
            said.contains("3.5 GB of memory and 20 GB of disk free") && !said.contains("unless")
        );
        assert!(said.ends_with("this window says so."));
        assert!(rule(least(None, Some(20.))).contains("has 20 GB of disk free"));
        assert_eq!(room_words(&done(), least(None, None)), None);
        assert!(all_the_same(false).contains("the test of the sandbox"));
        assert!(all_the_same(true).contains("does not test it again"));
    }

    #[test]
    fn a_runner_is_stopped_before_its_file_goes_and_only_by_a_name_that_is_known() {
        let unit = "ork-1a2b3c-loop-runner.service";
        let line = remove_runner(unit);
        assert!(line.starts_with(&format!("systemctl --user disable --now {unit} && rm ")));
        assert_eq!(
            line.matches("loop-runner").count(),
            line.matches(unit).count()
        );
        assert!(leave_runner(Some(unit)).ends_with(':'));
        let told = leave_runner(None);
        assert!(told.contains("first") && !told.contains("rm ") && !told.contains("systemctl"));
    }
}
