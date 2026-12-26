//! Whether the user wants less motion. The library of the window does not ask on Linux, so this asks the
//! settings portal, and goes on listening.
use ashpd::desktop::settings::{ReducedMotion, Setting, Settings};
use gpui_kit::{App, AsyncApp};

const GNOME: (&str, &str) = ("org.gnome.desktop.interface", "enable-animations");
const KDE: (&str, &str) = ("org.kde.kdeglobals.KDE", "AnimationDurationFactor");

pub fn follow(cx: &App) {
    cx.spawn(async move |cx| {
        // Without a portal nobody has said that he wants less.
        let Ok(settings) = Settings::new().await else {
            return;
        };
        let mut changes = match settings.receive_setting_changed().await {
            Ok(changes) => Box::pin(changes),
            Err(_) => return apply(&settings, cx).await,
        };
        apply(&settings, cx).await;
        while let Some(change) = next(&mut changes).await {
            if says_it(&change) {
                apply(&settings, cx).await;
            }
        }
    })
    .detach();
}

/// The next one of a stream.
pub async fn next<S: futures_core::Stream + Unpin>(stream: &mut S) -> Option<S::Item> {
    std::future::poll_fn(|cx| std::pin::Pin::new(&mut *stream).poll_next(cx)).await
}

fn says_it(change: &Setting) -> bool {
    let named = |(space, key)| change.namespace() == space && change.key() == key;
    named(GNOME) || named(KDE) || change.key() == "reduced-motion"
}

async fn apply(settings: &Settings, cx: &mut AsyncApp) {
    let wants = settings.reduced_motion().await.ok();
    let animates = settings.read::<bool>(GNOME.0, GNOME.1).await.ok();
    let factor = settings.read::<String>(KDE.0, KDE.1).await.ok();
    let less = wants_less(
        wants == Some(ReducedMotion::ReducedMotion),
        animates,
        factor.as_deref(),
    );
    cx.update(|cx| cx.set_reduce_motion(less));
}

/// Older desktops know no wish for less motion, only a switch for all animations.
fn wants_less(says_so: bool, animates: Option<bool>, factor: Option<&str>) -> bool {
    let factor = factor.and_then(|f| f.trim().parse::<f64>().ok());
    says_so || animates == Some(false) || factor == Some(0.)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_desktop_says_it_in_its_own_way() {
        assert!(!wants_less(false, None, None), "nobody said anything");
        assert!(!wants_less(false, Some(true), Some("1.4")));
        assert!(wants_less(true, Some(true), None));
        assert!(wants_less(false, Some(false), None));
        assert!(wants_less(false, None, Some("0")));
        assert!(!wants_less(false, None, Some("odd")));
    }
}
