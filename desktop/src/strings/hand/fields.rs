//! What he types: his own words, new work, what he looks for, and a time.
use super::super::clock;
use super::super::find::search;
use super::*;

impl Hand {
    /// Digits of a time are typed. They have no field of the window system.
    pub fn mode_of_time(&self) -> bool {
        matches!(self.field, Some(Field::Time { .. }))
    }

    pub(super) fn found_by(&mut self, by: i32) {
        if let Some(Field::Find { place, found, .. }) = &mut self.field {
            let last = found.hits.len().saturating_sub(1) as i32;
            *place = (*place as i32 + by).clamp(0, last) as usize;
        }
    }

    pub fn point_at_found(&mut self, at: usize) {
        if let Some(Field::Find { place, .. }) = &mut self.field {
            *place = at;
        }
    }

    pub(super) fn day_by(&mut self, by: i32) {
        if let Some(Field::Time { back, wrong, .. }) = &mut self.field {
            *back = (*back + by).max(0);
            *wrong = None;
        }
    }

    /// The text field has other words now.
    pub fn write(&mut self, words: &str, world: &World) {
        match &mut self.field {
            Some(Field::Words(id)) => {
                self.lost.remove(id);
                self.words.insert(*id, words.to_owned());
            }
            Some(Field::New { text, wrong, .. }) if text != words => {
                words.clone_into(text);
                *wrong = None;
            }
            Some(Field::Find { text, place, found }) if text != words => {
                *text = words.to_owned();
                *place = 0;
                *found = search(world.model, world.end, words);
            }
            _ => {}
        }
    }

    /// Any letter while a time is typed.
    pub fn letter(&mut self, letter: char, world: &World) {
        match letter.to_digit(10) {
            Some(digit) => self.digit(digit as u8, world),
            None => {
                if let Some(Field::Time { wrong, .. }) = &mut self.field {
                    *wrong = Some("Only digits, like 1942.".into());
                }
            }
        }
    }

    pub fn delete(&mut self) {
        if let Some(Field::Time { digits, wrong, .. }) = &mut self.field {
            digits.pop();
            *wrong = None;
        }
    }

    fn digit(&mut self, digit: u8, world: &World) {
        if let Some(Field::Time { digits, wrong, .. }) = &mut self.field {
            *wrong = None;
            digits.push(char::from(b'0' + digit));
            if digits.len() >= 4 {
                self.go_to_typed(world);
            }
        }
    }

    fn go_to_typed(&mut self, world: &World) {
        let Some(Field::Time {
            digits,
            back,
            wrong,
        }) = &mut self.field
        else {
            return;
        };
        let start = world.model.span().map_or(world.end, |s| s.0);
        match clock::typed(digits, *back, start, world.end, self.at) {
            Ok(typed) => {
                self.field = None;
                if matches!(
                    self.view,
                    View::One(_) | View::Change(_) | View::Day | View::Weeks
                ) {
                    self.view = View::All;
                }
                self.chosen = None;
                self.arrived = world.clock;
                self.go_to(typed.at, world);
                if let Some(note) = typed.note {
                    self.say(world, note);
                }
            }
            Err(why) => {
                *wrong = Some(why);
                digits.clear();
            }
        }
    }

    pub(super) fn field_enter(&mut self, world: &World, effects: &mut Vec<Effect>) {
        match &mut self.field {
            Some(Field::Words(id)) => {
                let id = *id;
                let words = self.words(id).trim().to_owned();
                if words.is_empty() {
                    return self.say(world, "Write something first, or close with Esc.");
                }
                let ask = self.asks(world).into_iter().find(|a| a.id == id);
                self.field = None;
                if let Some(ask) = ask {
                    self.give(ask, Give::Words(words), world);
                }
            }
            Some(Field::Time { digits, wrong, .. }) => match digits.len() {
                4.. => self.go_to_typed(world),
                _ => *wrong = Some("Type four digits, like 1942.".into()),
            },
            Some(Field::Find { place, found, .. }) => {
                let Some(hit) = found.hits.get(*place).cloned() else {
                    return self.say(world, "Nothing found.");
                };
                self.field = None;
                self.view = View::All;
                self.open(hit.work);
                match hit.line {
                    Some(line) => {
                        self.go_to(hit.at + 1., world);
                        effects.push(Effect::Line(hit.work, line));
                    }
                    None if hit.is_title() => self.now(world),
                    None => self.go_to(hit.at + 1., world),
                }
                self.hit = Some((hit, self.at)).filter(|(hit, _)| !hit.is_title());
            }
            Some(Field::New { .. }) => self.give_new(world),
            Some(Field::Line(_)) => effects.push(Effect::Part(Do::PartEnter)),
            None => {}
        }
    }
}
