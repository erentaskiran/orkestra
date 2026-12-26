//! Finds words in everything that is known: titles, what agents said, code and commands.
use super::model::{Facts, Model, Time, Work};

#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Sort {
    /// What a review found.
    Bug,
    Title,
    Said,
    Code,
    Command,
}

#[derive(Clone, PartialEq, Debug)]
pub struct Hit {
    pub work: u32,
    pub at: Time,
    pub sort: Sort,
    /// The line of code that was found.
    pub line: Option<u32>,
    pub text: String,
    /// The letters that were typed, as places of letters in `text`.
    pub marked: (usize, usize),
}

impl Hit {
    pub fn is_title(&self) -> bool {
        self.sort == Sort::Title
    }
}

#[derive(Clone, PartialEq, Debug, Default)]
pub struct Found {
    /// Bugs first, then titles, then the newest, and few of one sort from one work.
    pub hits: Vec<Hit>,
    /// How many there are without this limit.
    pub all: usize,
}

/// One letter finds too much.
pub const LEAST: usize = 2;
const OF_ONE_SORT: usize = 3;
/// Letters before the found ones, when these stand far to the right.
const BEFORE: usize = 34;

pub fn search(model: &Model, end: Time, words: &str) -> Found {
    let wanted: Vec<char> = words.trim().chars().map(plain).collect();
    let mut found = Found::default();
    if wanted.len() < LEAST {
        return found;
    }
    for work in &model.works {
        let mut hits = in_work(work, end, &wanted);
        hits.sort_by(|a, b| a.sort.cmp(&b.sort).then(b.at.total_cmp(&a.at)));
        found.all += hits.len();
        let mut last = (Sort::Bug, 0);
        hits.retain(|hit| {
            last = (hit.sort, if hit.sort == last.0 { last.1 + 1 } else { 1 });
            last.1 <= OF_ONE_SORT
        });
        found.hits.append(&mut hits);
    }
    let gone = model.past.over.iter();
    for (id, facts) in gone.filter(|(id, _)| model.find(**id).is_none()) {
        let at = facts.ended.unwrap_or(end);
        let hit = title(*id, facts, at, &wanted).filter(|_| at <= end);
        found.all += usize::from(hit.is_some());
        found.hits.extend(hit);
    }
    let order = |a: &Hit, b: &Hit| {
        a.sort
            .cmp(&b.sort)
            .then(b.at.total_cmp(&a.at))
            .then(b.work.cmp(&a.work))
    };
    found.hits.sort_by(order);
    found
}

fn in_work(work: &Work, end: Time, wanted: &[char]) -> Vec<Hit> {
    let mut hits: Vec<Hit> = Vec::new();
    let mut look = |sort, at: Time, line, text: &str| {
        let same = |h: &Hit| h.sort == sort && h.text == text;
        if at > end || hits.iter().any(same) {
            return;
        }
        if let Some(marked) = place(text, wanted) {
            hits.push(Hit {
                work: work.id,
                at,
                sort,
                line,
                text: text.to_owned(),
                marked,
            });
        }
    };
    for (place, bug) in work.facts.findings.iter().enumerate() {
        let line = work.bugs.iter().find(|b| b.finding == place);
        look(Sort::Bug, bug.at, line.map(|b| b.line), &bug.text);
    }
    for (at, text) in &work.said {
        look(
            Sort::Said,
            *at,
            None,
            &text.split_whitespace().collect::<Vec<_>>().join(" "),
        );
    }
    for (id, line) in work.lines.iter().enumerate() {
        let id = id as u32;
        if work.own(id) {
            look(Sort::Code, line.born, Some(id), line.text.trim());
        }
    }
    for act in work.acts.iter().filter(|a| a.is_command()) {
        look(Sort::Command, act.start, None, &act.what);
    }
    hits.extend(title(
        work.id,
        &work.facts,
        work.start().unwrap_or(end),
        wanted,
    ));
    for hit in &mut hits {
        cut_front(hit);
    }
    hits
}

/// A work by its title, the number of its issue or its own.
fn title(id: u32, facts: &Facts, at: Time, wanted: &[char]) -> Option<Hit> {
    let text = match facts.issue {
        Some(issue) => format!("{}   #{issue}   L{id}", facts.title),
        None => format!("{}   L{id}", facts.title),
    };
    Some(Hit {
        work: id,
        at,
        sort: Sort::Title,
        line: None,
        marked: place(&text, wanted)?,
        text,
    })
}

/// Without regard to capitals. The four letters I of Turkish are one.
fn plain(letter: char) -> char {
    match letter {
        'I' | 'İ' | 'ı' => 'i',
        _ => letter.to_lowercase().next().unwrap_or(letter),
    }
}

fn place(text: &str, wanted: &[char]) -> Option<(usize, usize)> {
    let letters: Vec<char> = text.chars().map(plain).collect();
    let from = letters.windows(wanted.len()).position(|w| w == wanted)?;
    Some((from, from + wanted.len()))
}

fn cut_front(hit: &mut Hit) {
    let (from, to) = hit.marked;
    if from <= BEFORE + 12 {
        return;
    }
    let skip = from - BEFORE;
    let rest: String = hit.text.chars().skip(skip).collect();
    hit.text = format!("…{rest}");
    hit.marked = (from - skip + 1, to - skip + 1);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn letters(text: &str) -> Vec<char> {
        text.chars().map(plain).collect()
    }

    #[test]
    fn capitals_and_the_turkish_i_do_not_matter() {
        for text in ["İSTANBUL", "istanbul", "ISTANBUL", "ıstanbul"] {
            assert_eq!(place(text, &letters("İstan")), Some((0, 5)), "{text}");
        }
        assert_eq!(place("büyük Ağaç", &letters("ağ")), Some((6, 8)));
        assert_eq!(place("ab", &letters("abc")), None);
    }

    #[test]
    fn a_hit_far_to_the_right_is_brought_near() {
        let mut hit = Hit {
            work: 1,
            at: 0.,
            sort: Sort::Code,
            line: None,
            text: format!("{}needle", "x".repeat(90)),
            marked: (90, 96),
        };
        cut_front(&mut hit);
        let marked: String = hit.text.chars().skip(hit.marked.0).take(6).collect();
        assert_eq!((hit.marked, &*marked), ((35, 41), "needle"));
    }

    #[test]
    fn it_finds_every_sort_but_few_of_each() {
        let mut model = Model::default();
        let rows: String = (0..9).map(|i| format!("\\n+shelf {i}")).collect();
        for event in [
            r#"{"k":"unit","t":1,"u":"L1/u1","is":"start","role":"green"}"#.to_owned(),
            r#"{"k":"say","t":2,"u":"L1/u1","text":"The shelf\nis empty."}"#.into(),
            r#"{"k":"call","t":2,"u":"L1/u1","id":"a","do":"edit","path":"a.py"}"#.into(),
            format!(
                r#"{{"k":"done","t":3,"u":"L1/u1","id":"a","do":"edit","ok":true,"diff":"@@ 0 1{rows}"}}"#
            ),
            r#"{"k":"call","t":5,"u":"L1/u1","id":"b","do":"run","cmd":"ls shelf"}"#.into(),
        ] {
            model.take(serde_json::from_str(&event).unwrap());
        }
        let found = search(&model, 9., "SHELF");
        let sorts: Vec<Sort> = found.hits.iter().map(|h| h.sort).collect();
        use Sort::{Code, Command, Said};
        assert_eq!(sorts, [Said, Code, Code, Code, Command]);
        assert_eq!(
            (found.all, &*found.hits[0].text),
            (11, "The shelf is empty.")
        );
        assert_eq!(search(&model, 2.5, "shelf").hits.len(), 1, "no future");
        assert_eq!(search(&model, 9., "s").all, 0);
    }

    #[test]
    fn a_work_that_the_window_has_let_go_is_found_by_title_and_number() {
        let mut model = Model::default();
        let facts = Facts {
            title: "Sort the shelves".into(),
            issue: Some(733),
            ended: Some(5.),
            ..Facts::default()
        };
        model.past.over = [(402, facts)].into();
        for words in ["shelves", "#733", "l402", "402"] {
            let found = search(&model, 9., words);
            let works: Vec<u32> = found.hits.iter().map(|h| h.work).collect();
            assert_eq!((found.all, works), (1, vec![402]), "{words}");
            assert!(found.hits[0].is_title());
        }
        model.bring_back(402);
        assert_eq!(search(&model, 9., "shelves").all, 1, "not twice");
    }
}
