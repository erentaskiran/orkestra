//! The brake in the hand of the user, for all works or for one.
use super::*;

impl Hand {
    /// The work ended while he thought about its stop.
    pub(super) fn leave_a_brake_without_work(&mut self, world: &World) {
        let one = self.brake.and_then(|b| b.one);
        let Some(work) = one.and_then(|id| world.work(id)) else {
            return;
        };
        let words = match (work.merged(self.at), self.failed(work)) {
            (true, _) => "It is merged.",
            (_, true) => "It has ended.",
            _ if self.asks(world).iter().any(|a| a.id.work == work.id) => {
                "It waits for your answer now."
            }
            _ => return,
        };
        self.brake = None;
        self.say(world, words);
    }

    /// Whether the user can stop it now: it runs, and does not wait for him already.
    pub(super) fn can_stop(&self, work: &Work, world: &World) -> bool {
        let over = work.merged(self.at) || self.failed(work);
        let asks = || self.asks(world).iter().any(|a| a.id.work == work.id);
        self.follows && !over && !asks()
    }

    pub(super) fn brake_one(&mut self, world: &World) {
        let id = self.at_hand(world);
        let Some(work) = id.and_then(|id| world.work(id)) else {
            return self.say(world, "Choose a work first, with ↑ ↓.");
        };
        self.now(world);
        if work.merged(self.at) {
            return self.say(world, "It is merged.");
        }
        if self.failed(work) {
            return self.say(world, "It has ended.");
        }
        if self.asks(world).iter().any(|a| a.id.work == work.id) {
            return self.say(world, "It already waits for your answer. x says no.");
        }
        self.leave_change();
        self.chosen = Some(Pick::Work(work.id));
        self.brake = Some(Brake::open(Some(work.id), &self.holds));
    }

    pub(super) fn brake_now(&mut self, world: &World, effects: &mut Vec<Effect>) {
        let Some(brake) = self.brake.take() else {
            return;
        };
        let before = self.holds.clone();
        let what = self.holds.set(brake, world.can, self.at, world.model);
        let orders = self.holds.orders_from(&before);
        effects.extend(orders.into_iter().map(Effect::Send));
        if let Brake {
            one: Some(work),
            notch: Notch::End,
        } = brake
        {
            self.acts.hold(On::Running(work), What::End, world.clock);
        }
        self.done(world, what, Undo::Holds(Box::new(before)));
    }

    pub(super) fn take_back_brake(&mut self, before: Holds, effects: &mut Vec<Effect>) {
        let orders = before.orders_from(&self.holds);
        for work in self.holds.all_ended() {
            if before.ended_at(work).is_none() {
                self.acts.undo(On::Running(work));
            }
        }
        self.holds = before;
        effects.extend(orders.into_iter().map(Effect::Send));
    }
}
