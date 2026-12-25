use gpui_kit::{Context, KeyDownEvent, Point, Window};

use crate::desk::Desk;

impl Desk {
    pub fn on_key(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        let keys = &event.keystroke;
        if keys.modifiers.platform || keys.modifiers.control || keys.modifiers.alt {
            return;
        }
        if keys.key == "escape" {
            return self.escape(window, cx);
        }
        if !self.focus.is_focused(window) {
            return;
        }
        let typed = keys.key_char.as_deref().unwrap_or(&keys.key);
        match (keys.key.as_str(), typed) {
            ("down", _) | (_, "j") => self.step(1, window, cx),
            ("up", _) | (_, "k") => self.step(-1, window, cx),
            ("left", _) | (_, "h") => self.pan(-30., window, cx),
            ("right", _) | (_, "l") => self.pan(30., window, cx),
            ("enter", _) => self.confirm(window, cx),
            (_, "/") => self.filter.update(cx, |f, cx| f.focus(window, cx)),
            (_, "+" | "=") => self.zoom(1.4, None, window, cx),
            (_, "-") => self.zoom(1. / 1.4, None, window, cx),
            (_, "0") => self.whole_day(cx),
            (_, "t") => self.switch_theme(cx),
            (_, "s") => self.load(!self.quiet, window, cx),
            (_, d) => match d.parse::<usize>() {
                Ok(n) => self.choose(n - 1, window, cx),
                Err(_) => return,
            },
        }
        cx.stop_propagation();
    }

    /// Closes the topmost thing: commands, a text field, the filter, then the selection.
    fn escape(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let typing = !self.focus.is_focused(window);
        let filtered = !self.filter.read(cx).value().is_empty();
        if self.palette_open {
            self.palette_open = false;
        } else if filtered {
            self.filter.update(cx, |f, cx| f.set_value("", window, cx));
        } else if !typing {
            self.select(None, window, cx);
        }
        self.focus.focus(window, cx);
        cx.notify();
    }

    fn step(&mut self, by: isize, window: &mut Window, cx: &mut Context<Self>) {
        let ids: Vec<u32> = self.rows(cx).iter().map(|w| w.id).collect();
        let at = self
            .selected
            .and_then(|id| ids.iter().position(|&i| i == id));
        let next = match at {
            Some(at) => at
                .saturating_add_signed(by)
                .min(ids.len().saturating_sub(1)),
            None if by > 0 => 0,
            None => ids.len().saturating_sub(1),
        };
        self.select(ids.get(next).copied(), window, cx);
        self.reveal(next, cx);
    }

    pub fn select(&mut self, id: Option<u32>, window: &mut Window, cx: &mut Context<Self>) {
        self.selected = id;
        self.score_follows = true;
        self.detail_scroll.set_offset(Point::default());
        self.show_draft(window, cx);
        cx.notify();
    }

    pub fn switch_theme(&mut self, cx: &mut Context<Self>) {
        self.dark = !self.dark;
        crate::theme::dress_inputs(self.dark, cx);
        cx.notify();
    }
}
