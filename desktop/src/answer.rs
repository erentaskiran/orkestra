//! Answering: choosing, writing, going from one question to the next, sending.

use gpui_kit::component::input::{InputEvent, TextareaState};
use gpui_kit::{Context, Entity, Window};
use std::time::Instant;

use crate::desk::{Desk, Draft};
use crate::model::{Group, Kind, Question};

impl Desk {
    pub fn draft(&self) -> Draft {
        let Some(work) = self.work() else {
            return Draft::default();
        };
        let n = work.questions.len();
        self.drafts.get(&work.id).cloned().unwrap_or(Draft {
            at: 0,
            picks: vec![0; n],
            texts: vec![String::new(); n],
        })
    }

    pub fn question(&self) -> Option<Question> {
        self.work()?.questions.get(self.draft().at).cloned()
    }

    /// Whether the user writes an own answer to question `i`, instead of taking a choice.
    pub fn writes(draft: &Draft, question: &Question, i: usize) -> bool {
        draft.picks[i] >= question.choices.len()
    }

    pub fn is_answered(draft: &Draft, question: &Question, i: usize) -> bool {
        !Self::writes(draft, question, i) || !draft.texts[i].trim().is_empty()
    }

    fn edit_draft(&mut self, edit: impl FnOnce(&mut Draft)) {
        if let Some(id) = self.selected {
            let mut draft = self.draft();
            edit(&mut draft);
            self.drafts.insert(id, draft);
        }
    }

    pub fn show_draft(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(question) = self.question() else {
            return;
        };
        let draft = self.draft();
        let text = draft.texts[draft.at].clone();
        self.answer.update(cx, |a, cx| {
            a.set_placeholder(question.hint, window, cx);
            a.set_value(text, window, cx);
        });
    }

    pub fn choose(&mut self, n: usize, window: &mut Window, cx: &mut Context<Self>) {
        let Some(question) = self.question() else {
            return;
        };
        let own = question.choices.len();
        if n > own {
            return;
        }
        self.edit_draft(|d| d.picks[d.at] = n);
        if n == own {
            self.answer.update(cx, |a, cx| a.focus(window, cx));
        } else {
            self.focus.focus(window, cx);
        }
        cx.notify();
    }

    pub fn go_to_question(&mut self, i: usize, window: &mut Window, cx: &mut Context<Self>) {
        self.edit_draft(|d| d.at = i);
        self.show_draft(window, cx);
        self.focus.focus(window, cx);
        if self.question().is_some_and(|q| q.choices.is_empty()) {
            self.answer.update(cx, |a, cx| a.focus(window, cx));
        }
        cx.notify();
    }

    /// Enter: takes the shown answer and opens the next question, or sends when all have one.
    pub fn confirm(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(work) = self.work() else { return };
        if work.group() != Group::You {
            return;
        }
        let (id, questions, draft) = (work.id, work.questions.clone(), self.draft());
        if !Self::is_answered(&draft, &questions[draft.at], draft.at) {
            return self.choose(questions[draft.at].choices.len(), window, cx);
        }
        if draft.at + 1 < questions.len() {
            return self.go_to_question(draft.at + 1, window, cx);
        }
        let open = (0..questions.len()).find(|&i| !Self::is_answered(&draft, &questions[i], i));
        if let Some(i) = open {
            return self.go_to_question(i, window, cx);
        }

        let now = self.now();
        if let Some(work) = self.day.works.iter_mut().find(|w| w.id == id) {
            work.go_on(now, Kind::Build, "You answered, the build goes on");
        }
        self.drafts.remove(&id);
        self.changed = Some((id, Instant::now()));
        self.focus.focus(window, cx);
        cx.notify();
    }

    pub fn on_answer(
        &mut self,
        answer: &Entity<TextareaState>,
        event: &InputEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match event {
            InputEvent::Change => {
                let text = answer.read(cx).value().to_string();
                self.edit_draft(|d| d.texts[d.at] = text);
            }
            InputEvent::Focus => {
                let own = self.question().map_or(0, |q| q.choices.len());
                self.edit_draft(|d| d.picks[d.at] = own);
            }
            InputEvent::PressEnter { shift: false, .. } => self.confirm(window, cx),
            _ => {}
        }
        cx.notify();
    }
}
