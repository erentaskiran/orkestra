//! A stop of ork: what it says, the field for the answer, and the bar with what the user can do.

use gpui_kit::component::Sizable;
use gpui_kit::component::input::Textarea;
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Role, Stateful, Window, div, px};
use std::time::Instant;

use crate::act::{Act, Acts, Draft};
use crate::desk::Desk;
use crate::detail::{MAIN_W, question, quiet_button, single};
use crate::format;
use crate::model::{Group, Work};
use crate::theme::{BASE, READ, mono, strong, text};

impl Desk {
    pub fn ask(&self, work: &Work) -> Div {
        let p = self.pal();
        let Some(stop) = &work.stop else { return div() };
        let read = |s: String| text(READ).line_height(px(23.)).child(s);
        let many = stop.questions.len() > 1;
        let questions = stop.questions.iter().enumerate().map(|(i, q)| {
            div()
                .flex()
                .pb_4()
                .when(many, |d| {
                    let number = mono(READ).line_height(px(23.)).text_color(p.ink3);
                    d.child(number.w(px(28.)).flex_none().child(format!("{}", i + 1)))
                })
                .child(read(q.trim().to_string()).flex_1().min_w_0())
        });
        let words = (!stop.asks || stop.questions.is_empty()).then(|| {
            text(READ + 2.)
                .line_height(px(26.))
                .child(stop.words.clone())
        });
        let detail = stop.questions.is_empty() && !stop.detail.is_empty();
        let detail = detail.then(|| {
            let color = if work.stopped_red() { p.fail } else { p.ink2 };
            div()
                .pt_1()
                .pb_4()
                .text_color(color)
                .child(stop.detail.clone())
        });
        div()
            .pb_4()
            .children(words)
            .children(detail)
            .children(questions)
    }

    fn field(&self, work: &Work, window: &Window, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let answer = self.answer.read(cx);
        let typing = answer.presentation().focus_handle().is_focused(window);
        let stop = work.stop.as_ref();
        let hint = match stop.map_or(0, |s| s.questions.len()) {
            _ if stop.is_some_and(|s| !s.asks) => "Tell ork how to go on",
            0 | 1 => "Write your answer",
            2 => "Answer both questions here",
            _ => "Answer all of them here",
        };
        let empty = answer.value().is_empty();
        let earlier = self.acts.is_for_an_earlier_stop(work).then(|| {
            div()
                .flex()
                .items_center()
                .gap_2()
                .pb_1()
                .text_color(p.you)
                .child("ork has stopped again since you wrote this. Read what it says now.")
                .child(
                    quiet_button("keep-text", "My text still fits", &p).on_click(cx.listener(
                        |desk, _, _, cx| {
                            if let Some(work) = desk.work().cloned() {
                                desk.acts.keep_for_this_stop(&work);
                            }
                            cx.notify();
                        },
                    )),
                )
        });
        let sending = self.acts.is_running(work.id).is_some();
        let doubt = self.acts.draft(work.id).filter(|_| !sending);
        let doubt = doubt.and_then(doubt_words);
        let doubt = doubt.map(|words| div().pb_1().text_color(p.ink2).child(words));
        let notes = div().max_w(px(MAIN_W)).children(doubt).children(earlier);
        div().px_8().pt_2().child(notes).child(
            div()
                .id("answer")
                .relative()
                .max_w(px(MAIN_W))
                .bg(p.side)
                .border_1()
                .border_color(if typing { p.ink2 } else { p.line })
                .px_2()
                .py_1()
                .child(
                    Textarea::new(&self.answer)
                        .small()
                        .aria_label(hint)
                        .appearance(false)
                        .text_size(px(READ)),
                )
                .children(empty.then(|| {
                    text(READ)
                        .absolute()
                        .top(px(8.))
                        .left(px(16.))
                        .text_color(p.ink3)
                        .child(hint)
                }))
                .on_click(cx.listener(|desk, _, window, cx| {
                    desk.answer.update(cx, |a, cx| a.focus(window, cx))
                })),
        )
    }

    /// A text that ork did not get for certain, after the work went on without it.
    pub fn unsent(&self, work: &Work, cx: &mut Context<Self>) -> Option<Div> {
        let p = self.pal();
        let id = work.id;
        let draft = self.acts.draft(id)?;
        if work.group() == Group::You || self.acts.is_running(id).is_some() {
            return None;
        }
        let text = draft.text.clone();
        Some(
            div()
                .pb_6()
                .child(
                    div()
                        .flex()
                        .items_center()
                        .text_color(p.ink2)
                        .child(div().pr_2().child(match draft.unsure {
                            Some(_) => "Not certain that ork has this text:",
                            None => "ork did not get this text from you:",
                        }))
                        .child(
                            quiet_button("copy-draft", "Copy", &p)
                                .on_click(cx.listener(move |desk, _, _, cx| desk.copy(&text, cx))),
                        )
                        .child(
                            quiet_button("drop-draft", "Throw away", &p).on_click(cx.listener(
                                move |desk, _, window, cx| {
                                    desk.acts.discard(id);
                                    desk.show_draft(window, cx);
                                    cx.notify();
                                },
                            )),
                        ),
                )
                .child(div().child(draft.text.clone()))
                .children(
                    doubt_words(draft).map(|words| div().pt_2().text_color(p.ink2).child(words)),
                ),
        )
    }

    /// Stays in place below the page, so that what can be done, and what came of it, is in sight.
    pub fn action_bar(&self, work: &Work, window: &Window, cx: &mut Context<Self>) -> Option<Div> {
        let p = self.pal();
        let said = self.outcome(work);
        if work.group() == Group::Finished && said.is_none() {
            return None;
        }
        let bar = div()
            .flex_none()
            .border_t_1()
            .border_color(p.line)
            .children(said)
            .children((work.group() == Group::You).then(|| self.field(work, window, cx)));
        let row = div().h(px(44.)).px_8().flex().items_center().gap_2();
        if self.acts.asks_to_cancel(work.id) {
            return Some(bar.child(self.cancel_question(cx)));
        }
        let button = |id, name: &'static str, act| {
            let offered = Acts::is_offered(work, act);
            let ready = self.acts.is_ready(work, act);
            offered.then(|| {
                quiet_button(id, name, &p)
                    .when(!ready, |d| d.text_color(p.ink3))
                    .on_click(single(
                        cx.listener(move |desk, _, window, cx| desk.act(act, window, cx)),
                    ))
            })
        };
        let again = button("again", "Go on without a word", Act::Again);
        let resume = button("resume", "Resume", Act::Resume);
        let pause = button("pause", "Pause", Act::Pause);
        let cancel = button("cancel", "Cancel this work…", Act::Cancel);
        let send = Acts::is_offered(work, Act::Answer).then(|| self.send_button(work, cx));
        let all_gone = work.group() == Group::Finished;
        Some(bar.when(!all_gone, |d| {
            d.child(
                row.children(send)
                    .children(again)
                    .children(resume.map(|r| r.ml(px(-8.))))
                    .children(pause.map(|r| r.ml(px(-8.))))
                    .child(div().flex_1())
                    .children(cancel.map(|c| c.mr(px(-8.)))),
            )
        }))
    }

    fn send_button(&self, work: &Work, cx: &mut Context<Self>) -> Stateful<Div> {
        let p = self.pal();
        let ready = self.acts.is_ready(work, Act::Answer);
        let busy = self.acts.is_running(work.id).map(|r| r.act);
        let name = match (busy, work.stop.as_ref().is_some_and(|s| s.asks)) {
            (Some(Act::Answer), _) => "Sending",
            (_, true) => "Send answer",
            (_, false) => "Send and go on",
        };
        div()
            .id("send")
            .debug_selector(|| "send".into())
            .role(Role::Button)
            .aria_label(name)
            .h(px(28.))
            .px_3()
            .mr_2()
            .flex()
            .items_center()
            .gap_3()
            .rounded(px(3.))
            .map(|d| match ready {
                true => d.bg(p.you).text_color(p.on_you).cursor_pointer(),
                false => d.bg(p.selected).text_color(p.ink2),
            })
            .child(strong(BASE).child(name))
            .child(text(BASE).child("Ctrl ↩"))
            .on_click(single(cx.listener(|desk, _, window, cx| {
                desk.act(Act::Answer, window, cx)
            })))
    }

    fn cancel_question(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let no = cx.listener(|desk, _, _, cx| {
            desk.acts.do_not_cancel();
            cx.notify();
        });
        let yes = cx.listener(|desk, _, window, cx| desk.yes_cancel(window, cx));
        div().px_8().py_2().child(question(
            "Cancel this work for good? A step that runs is stopped. Its branch and folder stay.",
            quiet_button("yes-cancel", "Yes, cancel it", &p)
                .border_1()
                .border_color(p.ink3)
                .on_click(single(yes)),
            quiet_button("no-cancel", "No", &p).on_click(no),
        ))
    }

    /// The action that runs, or what came of the last one.
    fn outcome(&self, work: &Work) -> Option<Div> {
        let p = self.pal();
        let now = Instant::now();
        let line = div().px_8().pt(px(9.)).pb(px(3.));
        if let Some(run) = self.acts.is_running(work.id) {
            let took = now.saturating_duration_since(run.since).as_secs_f64();
            let long = if took < 5. {
                "…".to_string()
            } else {
                format!(
                    ", for {} now. ork may be busy; it is not interrupted.",
                    format::ticking(took)
                )
            };
            return Some(
                line.text_color(p.ink2)
                    .child(format!("{}{long}", run.act.doing())),
            );
        }
        if let Some((id, act)) = self.is_busy_elsewhere(work.id) {
            let words = format!("{} L{id}. One thing at a time.", act.doing());
            return Some(line.text_color(p.ink2).child(words));
        }
        let said = self.acts.said(work.id, now)?;
        let off = self.feed.day.as_ref().is_some_and(|d| !d.health.runner);
        let off = said.good && off && work.group() != Group::Finished;
        let off = off.then_some(" The runner is off, so nothing goes on until it is started.");
        let text = format!("{}{}", said.text, off.unwrap_or_default());
        let ork = said.ork.lines().take(6).collect::<Vec<_>>().join("\n");
        Some(
            line.child(strong(BASE).child(text))
                .children((!ork.is_empty()).then(|| {
                    div()
                        .text_color(p.ink2)
                        .line_clamp(6)
                        .text_ellipsis()
                        .child(ork)
                })),
        )
    }
}

/// What ork has of a draft, or may have.
fn doubt_words(draft: &Draft) -> Option<String> {
    if draft.unsure.is_some() {
        return Some(
            "The last try had no clear end, so ork may have this text. What it has stands under “What you told ork”."
                .into(),
        );
    }
    let got = format::cut(draft.got.as_ref()?, 160).0;
    Some(format!("ork has only what you sent first: “{got}”"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_draft_says_what_ork_has_of_it() {
        let mut acts = Acts::default();
        let day = crate::wire::day(crate::wire::tests::DAY).unwrap();
        let work = day.works.iter().find(|w| w.id == 377).unwrap();
        acts.write(work, "first");
        assert_eq!(doubt_words(acts.draft(377).unwrap()), None);
        acts.choose(work, Act::Answer, Instant::now()).unwrap();
        let words = doubt_words(acts.draft(377).unwrap()).unwrap();
        assert!(words.contains("may have") && words.contains("What you told ork"));
        let draft = Draft {
            got: Some("first".into()),
            ..Draft::default()
        };
        assert!(doubt_words(&draft).unwrap().ends_with("“first”"));
    }
}
