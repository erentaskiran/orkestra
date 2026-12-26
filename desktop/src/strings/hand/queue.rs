//! What waits for its start: the way out of the queue, and the new work that he gives to ork.
use super::super::new_work::{self, FIRST_NEW, New, Stage, Unsent};
use super::*;

const AT_ORK: &str = "ork has it now. Wait until it stands in the queue.";

impl Hand {
    /// It waits for its start, and this moment is the one that is shown.
    pub fn is_queued(&self, work: u32, model: &Model) -> bool {
        self.follows && self.acts.done(On::Queued(work)).is_none() && waits(work, model)
    }

    /// This new work was sent, and ork has not shown it yet.
    pub fn is_at_ork(&self, work: u32) -> bool {
        let done = self.acts.done(On::New(work));
        done.is_some_and(|done| done.step > Step::Held)
    }

    pub fn goes_out(&self, work: u32) -> bool {
        self.acts.ready(On::Queued(work)).is_some()
    }

    /// What was given to ork here and is not in its snapshot yet, and what it did not take.
    pub fn new_works(&self) -> impl Iterator<Item = &New> {
        let given = self
            .acts
            .all_done()
            .filter_map(|(_, done)| match &done.what {
                What::New(new) => Some(new),
                _ => None,
            });
        given.chain(&self.refused_new)
    }

    /// How far this new work is, and whether that is bad.
    pub fn status_of_new(&self, work: u32, clock: f64) -> Option<(String, bool)> {
        let new = self.new_works().find(|new| new.id == work)?;
        Some(new.status(self.acts.done(On::New(work)), clock))
    }

    pub(super) fn queued_at_hand(&self, world: &World) -> Option<u32> {
        match (self.view, self.pick(world)) {
            (View::All, Some(Pick::Work(id))) => {
                Some(id).filter(|id| self.is_queued(*id, world.model))
            }
            _ => None,
        }
    }

    pub(super) fn prepare_out(&mut self, world: &World) {
        match self.queued_at_hand(world) {
            Some(id) if self.is_at_ork(id) => self.say(world, AT_ORK),
            Some(id) => _ = self.acts.prepare(On::Queued(id), What::End),
            None => {}
        }
    }

    pub(super) fn take_out(&mut self, id: u32, world: &World) {
        if self.is_at_ork(id) {
            return self.say(world, AT_ORK);
        }
        if id >= FIRST_NEW {
            self.acts.unprepare(On::Queued(id));
            self.acts.undo(On::New(id));
            self.refused_new.retain(|new| new.id != id);
            self.committed = world.clock;
            return self.deeds.retain(|d| d.undo != Undo::Act(On::New(id)));
        }
        self.chosen = None;
        let what = format!("L{id} into the queue");
        self.do_it(On::Queued(id), What::End, what, world);
    }

    /// ork has shown what was new here, or began what was to go out of the queue: to end it now would
    /// throw away what it does.
    pub(super) fn leave_a_queue(&mut self, world: &World) {
        self.acts.forget(|_, done| match &done.what {
            What::New(new) => new.is_shown(world.model, world.clock),
            _ => false,
        });
        let is_new = |id: u32| self.new_works().any(|new| new.id == id);
        let gone = |id: u32| match id >= FIRST_NEW {
            true => !is_new(id),
            false => !waits(id, world.model),
        };
        let held = |(on, done): (On, &Done)| (done.step == Step::Held).then_some(on);
        let prepared = self.acts.all_ready();
        let mine = prepared.chain(self.acts.all_done().filter_map(held));
        let gone: Vec<On> = mine
            .filter(|on| matches!(on, On::Queued(id) if gone(*id)))
            .collect();
        for on in gone {
            self.acts.unprepare(on);
            self.acts.undo(on);
            self.deeds.retain(|d| d.undo != Undo::Act(on));
            if matches!(on, On::Queued(id) if id < FIRST_NEW) {
                self.say(world, "It has started.");
            }
        }
        self.acts.forget(|on, done| match on {
            On::Queued(id) => done.step == Step::Taken && !waits(id, world.model),
            _ => false,
        });
    }

    /// Opens the field for new work: with the one that ork did not take, to be written again, or with
    /// what he has written before and not given.
    pub(super) fn begin_new(&mut self, world: &World, effects: &mut Vec<Effect>) {
        let unsent = match self.refused_new.is_empty() {
            true => self.typed_new.take().map(|(text, job)| (text, job, None)),
            false => {
                let new = self.refused_new.remove(0);
                Some((new.text, new.job, new.wrong))
            }
        };
        let (text, job, wrong) = match unsent {
            Some((text, job, wrong)) => (text, Some(job), wrong),
            None => (String::new(), None, None),
        };
        self.open_new(text, job, wrong, world, effects);
    }

    pub(super) fn open_new(
        &mut self,
        text: String,
        job: Option<String>,
        wrong: Option<String>,
        world: &World,
        effects: &mut Vec<Effect>,
    ) {
        self.brake = None;
        if self.view != View::Page {
            self.view = View::All;
            self.chosen = None;
        }
        self.now(world);
        let job = job.or(self.last_project.clone());
        let project = world
            .projects
            .iter()
            .position(|p| Some(&p.job) == job.as_ref());
        self.field = Some(Field::New {
            text: text.clone(),
            project: project.unwrap_or(0),
            wrong,
        });
        effects.push(Effect::Write(text));
        self.ask_where_to(world, effects);
    }

    fn ask_where_to(&self, world: &World, effects: &mut Vec<Effect>) {
        if let Some(Field::New { project, .. }) = &self.field
            && let Some(project) = world.projects.get(*project)
            && project.stands.is_none()
            && world.can.sentence
        {
            effects.push(Effect::Send(Order::WhereTo(project.job.clone())));
        }
    }

    pub(super) fn project_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        let many = world.projects.len() as i32;
        if many < 2 {
            return self.say(world, "ork knows only this project. Ctrl+K adds another.");
        }
        if let Some(Field::New { project, wrong, .. }) = &mut self.field {
            *project = (*project as i32 + by).rem_euclid(many) as usize;
            *wrong = None;
            self.last_project = Some(world.projects[*project].job.clone());
        }
        self.ask_where_to(world, effects);
    }

    /// The field closes, and what stands in it waits for the next time.
    pub(super) fn leave_new(&mut self, world: &World) {
        if let Some(Field::New { text, project, .. }) = self.field.take()
            && !text.trim().is_empty()
        {
            let job = world.projects.get(project).map(|p| p.job.clone());
            self.typed_new = Some((text, job.unwrap_or_default()));
        }
    }

    pub(super) fn give_new(&mut self, world: &World) {
        let given: Vec<New> = self.new_works().cloned().collect();
        let Some(Field::New {
            text,
            project,
            wrong,
        }) = &mut self.field
        else {
            return;
        };
        let checked = new_work::check(text, world.projects.get(*project), world, &given);
        let (text, project) = match checked {
            Ok(checked) => checked,
            Err(why) => {
                *wrong = Some(why);
                return;
            }
        };
        self.field = None;
        self.last_project = Some(project.job.clone());
        let new = self.new_of(text, project.job.clone(), None);
        let on = On::New(new.id);
        self.do_it(on, What::New(new), "the new work".into(), world);
    }

    fn new_of(&mut self, text: String, job: String, wrong: Option<String>) -> New {
        self.given_new += 1;
        New {
            id: FIRST_NEW + self.given_new,
            text,
            job,
            made: None,
            wrong,
        }
    }

    /// ork has made a work of it.
    pub fn began(&mut self, id: u32, work: Option<u32>, clock: f64) {
        if let Some(new) = self.acts.new_work_mut(id) {
            new.made = Some((clock, work));
        }
        self.acts.take_in(On::New(id));
    }

    /// New work that ork does not have for sure, for the next start of the window.
    pub fn unsent_new(&self, projects: &[Project]) -> Vec<Unsent> {
        let given = self
            .acts
            .all_done()
            .filter_map(|(_, done)| match &done.what {
                What::New(new) if done.step < Step::Taken => {
                    let sent = done.step == Step::Sent;
                    Some((new, if sent { Stage::Sent } else { Stage::Given }))
                }
                _ => None,
            });
        let refused = self.refused_new.iter().map(|new| (new, Stage::Given));
        let given = given.chain(refused).map(|(new, stage)| Unsent {
            text: new.text.clone(),
            job: new.job.clone(),
            stage,
        });
        let in_field = match &self.field {
            Some(Field::New { text, project, .. }) => {
                let job = projects.get(*project).map(|p| p.job.clone());
                Some((text.clone(), job.unwrap_or_default()))
            }
            _ => self.typed_new.clone(),
        };
        let typed = in_field.filter(|(text, _)| !text.trim().is_empty());
        let typed = typed.map(|(text, job)| Unsent {
            text,
            job,
            stage: Stage::Typed,
        });
        given.chain(typed).collect()
    }

    /// Takes up what the last window has left.
    pub(super) fn take_up_new(&mut self, unsent: &[Unsent]) {
        for new in unsent {
            let (text, job) = (new.text.clone(), new.job.clone());
            match new.stage.left() {
                None => self.typed_new = Some((text, job)),
                Some(why) => {
                    let new = self.new_of(text, job, Some(why.into()));
                    self.refused_new.push(new);
                }
            }
        }
    }
}

fn waits(work: u32, model: &Model) -> bool {
    let waits = |w: &Work| w.facts.queued.is_some() && w.facts.ended.is_none();
    model.find(work).is_some_and(waits)
}
