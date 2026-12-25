use crate::model::Kind::*;
use crate::model::{Choice, Question, Work};

pub fn works() -> Vec<Work> {
    vec![
        guest_cart(),
        order_language(),
        delivery_date(),
        search_typos(),
        invoices(),
        lazy_pictures(),
        newsletter(),
        single_use_codes(),
    ]
}

fn guest_cart() -> Work {
    Work::new(318, "Keep the cart when a guest signs in", 876.)
        .did(Plan, 9., &[
            (0., "Read the cart and the sign-in code"),
            (7., "Wrote five things that must be true when this is done"),
        ])
        .did(Build, 26., &[
            (0., "Moved the guest cart from the browser into the shop's database"),
            (11., "Sign-in now finds the guest cart"),
            (19., "Wrote six tests, five pass"),
            (25., "Stopped: two carts can meet, and the issue does not say what then"),
        ])
        .does(You, &[(0., "Asked you two questions")])
        .says("Two questions", "Two answers are missing before the build can go on.")
        .asks(vec![
            Question {
                ask: "A guest has things in the cart and signs in to an account that already has a cart. What should happen?",
                why: "The issue says that nothing may get lost. It does not say which cart wins.",
                choices: vec![
                    Choice {
                        label: "Put both carts together",
                        effect: "Nothing is lost. If the same item is in both, the customer sees two of it.",
                    },
                    Choice {
                        label: "Keep the newer cart",
                        effect: "Simple. The older cart disappears without a word.",
                    },
                    Choice {
                        label: "Ask the customer",
                        effect: "Nobody is surprised, but checkout gets one more page. About 40 min more.",
                    },
                ],
                hint: "Something else",
            },
            Question {
                ask: "How long should the shop remember the cart of a guest who does not come back?",
                why: "Today it is gone when the browser closes. The cleanup job can take any number of days.",
                choices: vec![],
                hint: "For example: 30 days, then delete it",
            },
        ])
}

fn order_language() -> Work {
    Work::new(305, "Send the order confirmation in the customer's language", 796.)
        .did(Plan, 7., &[(0., "Found four mail templates, all in English only")])
        .did(Build, 34., &[
            (0., "Split the texts from the templates"),
            (21., "Added German, French and Turkish"),
        ])
        .did(Check, 6., &[(0., "All 412 tests pass here")])
        .did(Review, 11., &[(0., "Reviewed, one small remark, nothing that blocks")])
        .did(Ci, 9., &[(0., "Opened pull request 1187"), (9., "The check \"mail-render\" is red")])
        .failed()
        .did(Build, 12., &[(0., "Second build: loaded the fonts that the check could not find")])
        .did(Check, 5., &[(0., "All 414 tests pass here")])
        .did(Review, 7., &[(0., "Reviewed again, no remarks")])
        .did(Ci, 8., &[(0., "Pushed to pull request 1187"), (8., "\"mail-render\" is red again, at the same line")])
        .failed()
        .does(You, &[(0., "Stopped and asked you")])
        .says("Red check", "The check \"mail-render\" on pull request 1187 failed twice at the same line. It passes here, so another build would only guess.")
        .asks(vec![Question {
            ask: "The check needs a Turkish locale that the CI machine does not have. How should it go on?",
            why: "\"mail-render\" failed twice at the same line on pull request 1187, and it passes here. ork may not change the CI setup without you.",
            choices: vec![
                Choice {
                    label: "Let ork add the locale to the CI setup",
                    effect: "One line in .ci/setup.sh, for this pull request only. Then the checks run again.",
                },
                Choice {
                    label: "Run the checks again, I have changed CI myself",
                    effect: "No new build. Takes about 8 min.",
                },
                Choice {
                    label: "Leave Turkish out for now",
                    effect: "Merges German and French, and opens an issue for Turkish.",
                },
            ],
            hint: "Something else",
        }])
        .shows(&[
            "mail-render  test_confirmation[tr_TR]",
            "  expected  \"12 Kasım 2026, 1.249,00 TL\"",
            "  got       \"12 November 2026, 1,249.00 TL\"",
            "  locale.Error: unsupported locale setting",
        ])
        .with_pull(1187)
}

fn delivery_date() -> Work {
    Work::new(321, "Show the delivery date on the product page", 902.)
        .did(
            Plan,
            8.,
            &[
                (0., "Read how the checkout works out the date"),
                (6., "Wrote four things that must be true when this is done"),
            ],
        )
        .does(
            Build,
            &[
                (
                    0.,
                    "Took the date calculation out of the checkout, so both pages can use it",
                ),
                (
                    5.,
                    "The product page shows the date for the default address",
                ),
                (
                    10.,
                    "Public holidays were missing, added them from the carrier's list",
                ),
            ],
        )
        .says(
            "Writing tests for public holidays",
            "Writing tests for orders on the day before a public holiday.",
        )
}

fn search_typos() -> Work {
    Work::new(
        314,
        "Search finds products when the name has a typing mistake",
        851.,
    )
    .did(
        Plan,
        10.,
        &[(
            0.,
            "Compared two ways to do it, chose the one the database already has",
        )],
    )
    .did(
        Build,
        41.,
        &[
            (0., "Turned on similar-word search for product names"),
            (
                16.,
                "\"cofee\" finds coffee, but \"tea\" now finds \"team shirt\"",
            ),
            (
                28.,
                "Short words must match exactly, longer ones may have one mistake",
            ),
            (
                37.,
                "Search takes 38 ms for 20,000 products, before it was 31 ms",
            ),
        ],
    )
    .did(
        Check,
        7.,
        &[(0., "All 418 tests pass, and the search stays under 50 ms")],
    )
    .does(
        Review,
        &[
            (
                0.,
                "A second agent reads the change without knowing how it was made",
            ),
            (8., "It tries 60 misspelled names from the search log"),
        ],
    )
    .says(
        "Trying 60 misspelled names",
        "Trying 60 misspelled names from last month's search log. 47 done, all found.",
    )
}

fn invoices() -> Work {
    Work::new(
        323,
        "Invoices as PDF, with the tax of each country on its own line, also for orders that go to more than one delivery address",
        917.,
    )
    .does(Plan, &[
        (0., "Read the order model and the three invoice templates"),
        (4., "An order can have up to five addresses, today the invoice prints the first"),
    ])
    .says("Reading the tax rules", "Reading how the shop works out tax for orders that go to two countries.")
}

fn lazy_pictures() -> Work {
    Work::new(
        309,
        "Load product pictures only when they come into view",
        832.,
    )
    .did(
        Plan,
        5.,
        &[(0., "Found 14 places that show product pictures")],
    )
    .did(
        Build,
        29.,
        &[
            (0., "One picture component instead of 14 copies"),
            (18., "The category page loads 3.1 MB less"),
        ],
    )
    .did(Check, 5., &[(0., "All tests pass")])
    .did(
        Review,
        12.,
        &[
            (0., "Reviewed by a second agent"),
            (
                11.,
                "Blocked: the page jumps while pictures load, because they have no height",
            ),
        ],
    )
    .did(
        Build,
        34.,
        &[
            (
                0.,
                "Second build: every picture keeps its place before it loads",
            ),
            (
                22.,
                "Old products have no stored size, a script now adds it",
            ),
        ],
    )
    .does(
        Check,
        &[
            (0., "Running all tests again"),
            (4., "Browser tests, 61 of 88 done"),
        ],
    )
    .says(
        "Browser tests, 61 of 88",
        "Running the browser tests, 61 of 88 done. No failure so far.",
    )
}

fn newsletter() -> Work {
    Work::new(325, "Newsletter sign-up in the footer", 917.)
        .does(Slot, &[(0., "Taken from your issues, uses the mail texts that \"Send the order confirmation\" changes")])
        .says("Starts after the order confirmation", "It uses the mail texts that \"Send the order confirmation in the customer's language\" changes, so it starts when that one is merged. Your decision there also frees this one.")
}

fn single_use_codes() -> Work {
    Work::new(326, "Discount codes that work only once", 912.)
        .does(Slot, &[(0., "Taken from your issues"), (0., "Changes the same files as \"Keep the cart when a guest signs in\"")])
        .says("Starts after the guest cart", "It changes the same files as \"Keep the cart when a guest signs in\", so it starts when that one is merged. Your two answers there also free this one.")
}
