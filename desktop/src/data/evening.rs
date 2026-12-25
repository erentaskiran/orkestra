use crate::model::Kind::*;
use crate::model::Work;

/// What was open at 15:24, as it had ended by 17:52. The newest first.
pub fn works() -> Vec<Work> {
    vec![
        Work::new(326, "Discount codes that work only once", 976.)
            .did(Plan, 6., &[(0., "Started when the guest cart was merged")])
            .did(Build, 24., &[(0., "A code is used up in one step with the order")])
            .did(Check, 5., &[(0., "All 431 tests pass")])
            .did(Review, 9., &[(0., "Reviewed, no remarks")])
            .did(Ci, 6., &[(0., "Opened pull request 1195")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1195, "A code can be marked \"works once\". Two orders at the same moment cannot both use it.", &[
                ("shop/discounts/redeem.py", 44, 8),
                ("web/admin/codes.tsx", 19, 2),
                ("tests/test_redeem.py", 57, 0),
            ]),
        Work::new(323, "Invoices as PDF, with the tax of each country on its own line, also for orders that go to more than one delivery address", 917.)
            .did(Plan, 12., &[(0., "Read the order model and the three invoice templates")])
            .did(Build, 58., &[(0., "One invoice, with one block per address"), (40., "Tax lines add up to the cent")])
            .did(Check, 7., &[(0., "All 429 tests pass")])
            .did(Review, 16., &[(0., "Reviewed, recalculated 200 orders by hand")])
            .did(Ci, 8., &[(0., "Opened pull request 1194")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1194, "Every order has an invoice as PDF. Tax is listed for each country, and an order to several addresses gets one invoice with a block for each.", &[
                ("shop/invoices/pdf.py", 188, 0),
                ("shop/invoices/tax_lines.py", 73, 21),
                ("shop/invoices/templates/invoice.html", 96, 140),
                ("tests/test_invoice_pdf.py", 164, 0),
            ]),
        Work::new(325, "Newsletter sign-up in the footer", 949.)
            .did(Plan, 4., &[(0., "Started when the order confirmation was merged")])
            .did(Build, 18., &[(0., "Form in the footer, with a mail to confirm")])
            .did(Check, 3., &[(0., "All tests pass")])
            .did(Review, 7., &[(0., "Reviewed, no remarks")])
            .did(Ci, 6., &[(0., "Opened pull request 1192")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1192, "Visitors can sign up in the footer. The address counts only after they confirm it by mail.", &[
                ("web/layout/footer.tsx", 41, 3),
                ("shop/newsletter/signup.py", 52, 0),
                ("tests/test_signup.py", 48, 0),
            ]),
        Work::new(318, "Keep the cart when a guest signs in", 876.)
            .did(Plan, 9., &[(0., "Read the cart and the sign-in code")])
            .did(Build, 26., &[(0., "Moved the guest cart into the shop's database")])
            .did(You, 21., &[(0., "Asked you two questions"), (21., "You answered: put both together, keep them 30 days")])
            .did(Build, 14., &[(0., "Both carts are put together at sign-in")])
            .did(Check, 5., &[(0., "All 424 tests pass")])
            .did(Review, 11., &[(0., "Reviewed, no remarks")])
            .did(Ci, 7., &[(0., "Opened pull request 1191")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1191, "A guest keeps the cart at sign-in. If the account already has one, both are put together, as you decided. Guest carts are deleted after 30 days.", &[
                ("shop/cart/merge.py", 67, 0),
                ("shop/cart/store.py", 49, 38),
                ("shop/jobs/cleanup.py", 12, 1),
                ("tests/test_cart_merge.py", 104, 0),
            ]),
        Work::new(314, "Search finds products when the name has a typing mistake", 851.)
            .did(Plan, 10., &[(0., "Compared two ways to do it")])
            .did(Build, 41., &[(0., "Turned on similar-word search for product names")])
            .did(Check, 7., &[(0., "All 418 tests pass")])
            .did(Review, 22., &[(0., "Reviewed, tried 60 misspelled names")])
            .did(Ci, 6., &[(0., "Opened pull request 1190")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1190, "\"cofee\" finds coffee. Words of up to four letters must match exactly, longer ones may have one mistake.", &[
                ("shop/search/query.py", 46, 12),
                ("migrations/0062_similar_words.sql", 6, 0),
                ("tests/test_search.py", 83, 4),
            ]),
        Work::new(321, "Show the delivery date on the product page", 902.)
            .did(Plan, 8., &[(0., "Read how the checkout works out the date")])
            .did(Build, 27., &[(0., "Both pages use the same calculation"), (10., "Added public holidays")])
            .did(Check, 4., &[(0., "All 423 tests pass")])
            .did(Review, 9., &[(0., "Reviewed, no remarks")])
            .did(Ci, 6., &[(0., "Opened pull request 1193")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1193, "The product page shows the delivery date for the customer's address. It knows weekends and public holidays.", &[
                ("shop/delivery/date.py", 64, 0),
                ("shop/checkout/summary.py", 5, 41),
                ("web/product/delivery.tsx", 37, 0),
                ("tests/test_delivery_date.py", 88, 0),
            ]),
        Work::new(305, "Send the order confirmation in the customer's language", 796.)
            .did(Plan, 7., &[(0., "Found four mail templates, all in English only")])
            .did(Build, 34., &[(0., "Split the texts from the templates")])
            .did(Check, 6., &[(0., "All 412 tests pass here")])
            .did(Review, 11., &[(0., "Reviewed, one small remark")])
            .did(Ci, 9., &[(0., "Opened pull request 1187"), (9., "\"mail-render\" is red")])
            .failed()
            .did(Build, 12., &[(0., "Second build: loaded the missing fonts")])
            .did(Check, 5., &[(0., "All 414 tests pass here")])
            .did(Review, 7., &[(0., "Reviewed again, no remarks")])
            .did(Ci, 8., &[(0., "Pushed again"), (8., "\"mail-render\" is red at the same line")])
            .failed()
            .did(You, 42., &[(0., "Stopped and asked you"), (42., "You answered: add the locale to the CI setup")])
            .did(Build, 3., &[(0., "Third build: one line in the CI setup")])
            .did(Ci, 8., &[(0., "Pushed again, all checks are green")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1187, "Customers get the confirmation in English, German, French or Turkish, with dates and amounts written the local way.", &[
                ("shop/mail/confirmation.py", 38, 22),
                ("shop/mail/texts/", 212, 0),
                (".ci/setup.sh", 1, 0),
                ("tests/test_confirmation.py", 91, 6),
            ]),
        Work::new(309, "Load product pictures only when they come into view", 832.)
            .did(Plan, 5., &[(0., "Found 14 places that show product pictures")])
            .did(Build, 29., &[(0., "One picture component instead of 14 copies")])
            .did(Check, 5., &[(0., "All tests pass")])
            .did(Review, 12., &[(0., "Reviewed by a second agent"), (11., "Blocked: the page jumps while pictures load")])
            .did(Build, 34., &[(0., "Second build: every picture keeps its place")])
            .did(Check, 9., &[(0., "All tests pass")])
            .did(Review, 8., &[(0., "Reviewed again, the point is fixed")])
            .did(Ci, 5., &[(0., "Opened pull request 1196")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1196, "The category page loads 3.1 MB less at first. Pictures load when they come near the screen and keep their place until then.", &[
                ("web/shared/picture.tsx", 72, 0),
                ("web/", 41, 187),
                ("shop/jobs/picture_sizes.py", 55, 0),
                ("tests/picture.test.ts", 64, 0),
            ]),
    ]
}
