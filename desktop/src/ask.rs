use gpui_kit::component::Sizable;
use gpui_kit::component::input::Textarea;
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Stateful, Window, div, px};

use crate::desk::{Desk, Draft};
use crate::model::{Question, Work};
use crate::theme::{BASE, MONO, READ, mono, strong, text};

const NUMBER_W: f32 = 28.;

impl Desk {
    pub fn ask(&self, work: &Work, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let draft = self.draft();
        let questions = work.questions.iter().enumerate().map(|(i, q)| {
            if i == draft.at {
                self.open_question(q, &draft, window, cx).into_any_element()
            } else {
                self.closed_question(q, &draft, i, cx).into_any_element()
            }
        });
        let questions: Vec<_> = questions.collect();

        div()
            .pb_8()
            .children(questions)
            .children((!work.output.is_empty()).then(|| output(work, &p)))
    }

    /// Stays in place below the page, so that sending is always in sight.
    pub fn send_bar(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let Some((work, question)) = self.work().zip(self.question()) else {
            return div();
        };
        let draft = self.draft();
        let many = work.questions.len() > 1;
        let last = draft.at + 1 == work.questions.len();
        let ready = Self::is_answered(&draft, &question, draft.at);
        let action = match (last, many, ready) {
            (false, _, _) => "Next question",
            (true, true, _) => "Send both answers",
            (true, false, _) => "Send answer",
        };
        let send = div()
            .id("send")
            .h(px(28.))
            .px_3()
            .flex()
            .items_center()
            .gap_3()
            .rounded(px(3.))
            .map(|d| {
                if ready {
                    d.bg(p.you).text_color(p.on_you)
                } else {
                    d.bg(p.selected).text_color(p.ink2)
                }
            })
            .child(strong(BASE).child(action))
            .child(text(BASE).child("↩"))
            .on_click(cx.listener(|desk, _, window, cx| desk.confirm(window, cx)));

        let hint = match (question.choices.len(), ready) {
            (0, false) => "Write an answer first".to_string(),
            (0, true) => String::new(),
            (n, _) => format!("1 to {} to choose", n + 1),
        };
        div()
            .flex_none()
            .h(px(44.))
            .px_8()
            .flex()
            .items_center()
            .gap_4()
            .border_t_1()
            .border_color(p.line)
            .child(send)
            .child(div().text_color(p.ink3).child(hint))
    }

    fn open_question(
        &self,
        q: &Question,
        draft: &Draft,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Div {
        let p = self.pal();
        let choices = q.choices.iter().enumerate().map(|(i, choice)| {
            let mark = (i == 0).then(|| {
                div()
                    .flex_none()
                    .text_color(p.ink2)
                    .child("ork suggests this")
            });
            self.choice_row(i, draft.picks[draft.at] == i, cx).child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(
                        div()
                            .flex()
                            .items_baseline()
                            .gap_4()
                            .child(
                                strong(READ)
                                    .flex_1()
                                    .min_w_0()
                                    .line_height(px(22.))
                                    .child(choice.label),
                            )
                            .children(mark),
                    )
                    .child(div().text_color(p.ink2).child(choice.effect)),
            )
        });
        let choices: Vec<_> = choices.collect();
        let own = q.choices.len();
        let writes = Self::writes(draft, q, draft.at);
        let typing = self
            .answer
            .read(cx)
            .presentation()
            .focus_handle()
            .is_focused(window);
        let field = Textarea::new(&self.answer)
            .xsmall()
            .appearance(false)
            .text_size(px(READ));
        let field = if own > 0 {
            self.choice_row(own, writes, cx)
                .child(div().flex_1().min_w_0().ml(px(-4.)).child(field))
        } else {
            div()
                .id("free")
                .py_2()
                .border_b_1()
                .border_color(if typing { p.ink2 } else { p.line })
                .child(div().ml(px(-4.)).child(field))
        };
        div()
            .pb_2()
            .child(text(READ + 2.).line_height(px(25.)).child(q.ask))
            .child(div().pt_1().pb_3().text_color(p.ink2).child(q.why))
            .children(choices)
            .child(field)
    }

    fn choice_row(&self, i: usize, chosen: bool, cx: &mut Context<Self>) -> Stateful<Div> {
        let p = self.pal();
        div()
            .id(("choice", i))
            .mx(px(-12.))
            .px_3()
            .py(px(5.))
            .flex()
            .items_baseline()
            .when(chosen, |d| d.bg(p.selected))
            .when(!chosen, |d| d.hover(|s| s.bg(p.hover)))
            .child(
                mono(READ)
                    .w(px(NUMBER_W))
                    .flex_none()
                    .text_color(if chosen { p.ink } else { p.ink3 })
                    .child(format!("{}", i + 1)),
            )
            .on_click(cx.listener(move |desk, _, window, cx| desk.choose(i, window, cx)))
    }

    fn closed_question(
        &self,
        q: &Question,
        draft: &Draft,
        i: usize,
        cx: &mut Context<Self>,
    ) -> Stateful<Div> {
        let p = self.pal();
        let answered = i < draft.at && Self::is_answered(draft, q, i);
        let reply = match answered {
            false => format!("Question {}", i + 1),
            true if Self::writes(draft, q, i) => draft.texts[i].clone(),
            true => q.choices[draft.picks[i]].label.to_string(),
        };
        div()
            .id(("question", i))
            .mx(px(-12.))
            .px_3()
            .py_2()
            .mb_2()
            .hover(|s| s.bg(p.hover))
            .child(div().truncate().text_color(p.ink2).child(q.ask))
            .child(
                strong(BASE)
                    .truncate()
                    .text_color(if answered { p.ink } else { p.ink3 })
                    .child(reply),
            )
            .on_click(cx.listener(move |desk, _, window, cx| desk.go_to_question(i, window, cx)))
    }
}

fn output(work: &Work, p: &crate::theme::Palette) -> Div {
    let lines = work.output.iter().enumerate().map(|(i, line)| {
        let color = if i == 0 { p.fail } else { p.ink2 };
        div().whitespace_nowrap().text_color(color).child(*line)
    });
    div()
        .mt_5()
        .pl_3()
        .border_l_1()
        .border_color(p.fail)
        .font_family(MONO)
        .text_size(px(12.))
        .line_height(px(18.))
        .overflow_hidden()
        .children(lines)
}
