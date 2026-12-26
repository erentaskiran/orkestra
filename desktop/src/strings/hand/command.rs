//! A command that has given no sign for long, and its end.
use super::super::say;
use super::*;
use crate::wire::Waiting;

impl Hand {
    pub(super) fn leave_a_command_that_ended(&mut self, world: &World) {
        if !self.follows {
            return;
        }
        let ended = |on: On| {
            let On::Command(id) = on else {
                return None;
            };
            let (work, start) = (world.work(id)?, self.ready_command(id)?.start);
            let runs = |act: &Act| act.start == start && act.end > self.at;
            (!work.acts.iter().any(runs)).then_some(on)
        };
        let ended = self.acts.all_ready().find_map(ended);
        if let Some(on) = ended {
            self.acts.unprepare(on);
            self.say(world, "The command has ended by itself.");
        }
    }

    fn ready_command(&self, work: u32) -> Option<&Command> {
        match self.acts.ready(On::Command(work))? {
            What::EndCommand(command) => Some(command),
            _ => None,
        }
    }

    /// The command of a work that has given no sign for long and that ork can end.
    pub fn silent<'a>(&self, work: &'a Work, can: Can) -> Option<&'a Act> {
        let here = self.follows && can.end_command;
        let stands = self.holds.stands_at(work, self.at).is_some();
        let act = say::silent(work, self.at).map(|(_, act)| act);
        act.filter(|act| here && !stands && !self.goes_without(work.id, act))
    }

    pub(super) fn silent_at_hand<'a>(&self, world: &World<'a>) -> Option<(&'a Work, &'a Act)> {
        let id = match (self.view, self.pick(world)) {
            (View::One(id), _) | (View::All, Some(Pick::Work(id))) => id,
            _ => return None,
        };
        let work = world.work(id)?;
        Some((work, self.silent(work, world.can)?))
    }

    pub(super) fn prepare_the_end_of(&mut self, work: u32, act: &Act) {
        let command = Command {
            start: act.start,
            asked: false,
            waiting: None,
        };
        self.acts
            .prepare(On::Command(work), What::EndCommand(command));
    }

    /// The end of this command is prepared.
    pub fn ends(&self, work: u32, act: &Act) -> bool {
        self.ready_command(work)
            .is_some_and(|c| c.start == act.start)
    }

    /// The user has ended this command.
    pub fn goes_without(&self, work: u32, act: &Act) -> bool {
        let done = self.acts.done(On::Command(work)).map(|d| &d.what);
        matches!(done, Some(What::EndCommand(c)) if c.start == act.start)
    }

    /// The command as ork found it, once it was asked. Until then what the agent typed.
    pub fn line_of<'a>(&'a self, work: u32, act: &'a Act) -> &'a str {
        let ready = self.ready_command(work);
        let ready = ready.filter(|c| c.start == act.start);
        let line = ready.and_then(|c| Some(&*c.waiting.as_ref()?.line));
        line.and_then(|l| l.lines().next()).unwrap_or(&act.what)
    }

    /// ork has said which command it would end.
    pub fn waits(&mut self, work: u32, waiting: Waiting) {
        for (on, what) in self.acts.ready_mut() {
            if let What::EndCommand(command) = what
                && on == On::Command(work)
            {
                command.waiting = Some(waiting.clone());
            }
        }
    }

    /// Asks once for each prepared one which command it is.
    pub(super) fn questions_about_commands(&mut self) -> Vec<Order> {
        let ask = |(on, what): (On, &mut What)| match (on, what) {
            (On::Command(work), What::EndCommand(command)) => {
                let asked = std::mem::replace(&mut command.asked, true);
                (!asked).then_some(Order::AskCommand(work))
            }
            _ => None,
        };
        self.acts.ready_mut().filter_map(ask).collect()
    }
}
