//! What ork was told about one work, how it went from step to step, and its addresses.
use super::model;
use super::start::{Does, Page};
use crate::format;
use crate::model::{Detail, Work};

pub fn page(
    shown: Option<&model::Work>,
    work: Option<&Work>,
    detail: Option<&Detail>,
    copied: Option<&str>,
) -> Page {
    let title = shown.map_or("", |w| &w.facts.title);
    let mut page = Page {
        enter: "copy it",
        ..Page::new(title)
    };
    let Some(work) = work else {
        return page.says("ork does not list this work any more.");
    };
    let pull = work
        .pull
        .map(|n| format!("Address of the pull request #{n}"));
    let issue = work.issue.map(|n| format!("Address of the issue #{n}"));
    for (words, url) in [(issue, &work.issue_url), (pull, &work.pull_url)] {
        if let (Some(words), Some(url)) = (words, url) {
            let beside = if copied == Some(url) { "copied" } else { url };
            page = page.row(words, beside, Does::Copy(url.clone()));
        }
    }
    let Some(detail) = detail else {
        return page.says("ork looks it up.");
    };
    if !detail.told.is_empty() {
        page = page.strong("What you told it");
        page = detail.told.iter().fold(page, Page::quote);
    }
    page = page.strong("Its steps");
    for span in work.told_spans(f64::INFINITY) {
        let (what, facts) = step(span);
        page = page.step(what, facts);
        if let Some(error) = detail.error_in(span).filter(|_| span.failed) {
            page = page.quote(error);
        }
    }
    page.strong("What it was asked to do")
        .quote(&detail.request)
}

/// "19:03    Build, round 2", and its columns: how long, how much, and why it ended.
fn step(span: &crate::model::Span) -> (String, String) {
    let name = span.kind.name();
    let title = match span.round {
        0 | 1 => name.to_string(),
        round => format!("{name}, round {round}"),
    };
    let length = match span.end {
        Some(end) => super::say::length(end - span.start),
        None => "goes on".into(),
    };
    let money = Some(span.usd).filter(|usd| *usd > 0.).map(format::money);
    let why = span.why.clone().unwrap_or_default();
    (
        format!("{}    {title}", format::clock(span.start)),
        [length, money.unwrap_or_default(), why].join("\t"),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Unit;

    #[test]
    fn it_says_what_was_asked_and_what_he_answered() {
        let day = crate::wire::day(crate::wire::tests::DAY).unwrap();
        let work = day.works.iter().find(|w| w.id == 380).unwrap();
        let mut model = model::Model::default();
        let shown = model.work(380);
        shown.facts.title = "Films on the shelf".into();
        let none = page(Some(shown), Some(work), None, None);
        assert!(none.parts.iter().any(|p| p.words == "ork looks it up."));
        let detail = Detail {
            id: 380,
            units: Vec::<Unit>::new(),
            told: vec!["Take (a).".into()],
            request: "Put the films there.".into(),
        };
        let page = page(Some(shown), Some(work), Some(&detail), None);
        let words: Vec<&str> = page.parts.iter().map(|p| &*p.words).collect();
        assert!(words.contains(&"Take (a).") && words.contains(&"Put the films there."));
        assert!(words.iter().any(|w| w.ends_with("Build")), "{words:?}");
        assert!(!page.choices().is_empty(), "its address can be copied");
    }
}
