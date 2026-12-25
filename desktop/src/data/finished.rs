use crate::model::Kind::*;
use crate::model::Work;

/// Merged before 15:24, the newest first.
pub fn works() -> Vec<Work> {
    vec![
        Work::new(311, "Basket total jumps while the page loads", 816.)
            .did(Plan, 4., &[(0., "The total is drawn before the prices arrive")])
            .did(Build, 16., &[(0., "The total waits for the prices and keeps its width")])
            .did(Check, 3., &[(0., "All 415 tests pass")])
            .did(Review, 8., &[(0., "Reviewed, no remarks")])
            .did(Ci, 6., &[(0., "Opened pull request 1189")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1189, "The basket shows the total once, when all prices are there. Until then it shows a dash of the same width, so nothing moves.", &[
                ("web/basket/total.tsx", 24, 11),
                ("web/basket/basket.css", 6, 2),
                ("tests/basket_total.test.ts", 38, 0),
            ]),
        Work::new(301, "Faster order history for customers with many orders", 722.)
            .did(Plan, 9., &[(0., "Measured first: 4.2 s for a customer with 900 orders")])
            .did(You, 11., &[(0., "Asked if old orders may load later"), (11., "You answered: yes, show the last 50 first")])
            .did(Build, 44., &[(0., "Loads 50 orders at a time"), (30., "One query instead of one per order")])
            .did(Check, 8., &[(0., "0.18 s for the same customer")])
            .did(Review, 13., &[(0., "Reviewed, two small remarks, both fixed in place")])
            .did(Ci, 8., &[(0., "Opened pull request 1188")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1188, "The order history opens in 0.2 s instead of 4.2 s for the largest customer. It shows the last 50 orders, and older ones load while scrolling, as you decided.", &[
                ("shop/orders/history.py", 71, 48),
                ("shop/orders/queries.py", 33, 90),
                ("web/account/orders.tsx", 52, 17),
                ("migrations/0061_order_index.sql", 4, 0),
                ("tests/test_order_history.py", 96, 3),
            ]),
        Work::new(306, "Back in stock e-mail goes out twice", 760.)
            .did(Plan, 6., &[(0., "Two workers can take the same message")])
            .did(Build, 21., &[(0., "A message is now locked before it is sent")])
            .did(Check, 4., &[(0., "All 409 tests pass")])
            .did(Review, 10., &[(0., "Reviewed, tried it with eight workers at once")])
            .did(Ci, 6., &[(0., "Opened pull request 1186")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1186, "Each customer gets the e-mail once, also when several workers run. Messages that were already waiting twice were removed.", &[
                ("shop/mail/queue.py", 29, 12),
                ("shop/mail/stock_alert.py", 8, 5),
                ("tests/test_mail_queue.py", 61, 0),
            ]),
        Work::new(297, "Stock count goes below zero", 691.)
            .did(Plan, 8., &[(0., "Two orders in the same second can both take the last item")])
            .did(Build, 37., &[(0., "The stock is taken in one step with the order")])
            .did(Check, 6., &[(0., "All 401 tests pass")])
            .did(Review, 14., &[(0., "Reviewed by a second agent"), (13., "Blocked: a cancelled payment does not give the item back")])
            .did(Build, 19., &[(0., "Second build: a cancelled payment gives the item back")])
            .did(Check, 5., &[(0., "All 404 tests pass")])
            .did(Review, 8., &[(0., "Reviewed again, the point is fixed")])
            .did(Ci, 7., &[(0., "Opened pull request 1185")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1185, "Two orders can no longer take the same last item. The first review found that a cancelled payment kept the item, and the second build fixed that.", &[
                ("shop/stock/reserve.py", 58, 31),
                ("shop/orders/place.py", 22, 19),
                ("shop/payments/cancel.py", 14, 2),
                ("tests/test_stock.py", 122, 8),
            ]),
        Work::new(303, "Remove the old payment page", 748.)
            .did(Plan, 5., &[(0., "Nothing has linked to it since spring")])
            .did(Build, 17., &[(0., "Removed the page and what only it used")])
            .did(Check, 5., &[(0., "All tests pass")])
            .did(Review, 9., &[(0., "Reviewed, no remarks")])
            .did(Ci, 6., &[(0., "Opened pull request 1184")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1184, "The old payment page is gone, with 1,204 lines that only it used. Old links lead to the checkout.", &[
                ("web/payment_old/", 0, 1131),
                ("shop/routes.py", 2, 9),
                ("shop/payments/legacy.py", 0, 64),
            ]),
        Work::new(302, "Address form accepts postcodes with a space", 724.)
            .did(Plan, 3., &[(0., "The rule allows digits only")])
            .did(Build, 8., &[(0., "Each country has its own rule now")])
            .did(Check, 3., &[(0., "All tests pass")])
            .did(Review, 4., &[(0., "Reviewed, no remarks")])
            .did(Ci, 5., &[(0., "Opened pull request 1183")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1183, "Postcodes such as \"SW1A 1AA\" and \"114 55\" are accepted. The shop stores them the way the customer typed them.", &[
                ("shop/address/postcode.py", 31, 6),
                ("tests/test_postcode.py", 27, 0),
            ]),
        Work::new(300, "Sort reviews by date", 710.)
            .did(Plan, 4., &[(0., "Reviews come in the order of their number")])
            .did(Build, 15., &[(0., "Newest first, with a switch for best first")])
            .did(Check, 4., &[(0., "All tests pass")])
            .did(Review, 7., &[(0., "Reviewed, no remarks")])
            .did(Ci, 5., &[(0., "Opened pull request 1182")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1182, "Reviews show the newest first. A small switch above them sorts by rating.", &[
                ("web/product/reviews.tsx", 34, 9),
                ("shop/reviews/list.py", 11, 4),
                ("tests/test_reviews.py", 25, 0),
            ]),
        Work::new(296, "Round prices the same way everywhere", 691.)
            .did(Plan, 4., &[(0., "Found three ways to round")])
            .did(Build, 12., &[(0., "One function, used in 17 places")])
            .did(Check, 3., &[(0., "All tests pass")])
            .did(Review, 6., &[(0., "Reviewed, compared 5,000 old invoices, no difference")])
            .did(Ci, 5., &[(0., "Opened pull request 1181")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1181, "Product page, basket and invoice now round with the same function. None of 5,000 old invoices changes.", &[
                ("shop/money.py", 18, 3),
                ("shop/", 21, 44),
                ("tests/test_money.py", 40, 0),
            ]),
        Work::new(299, "Wish list button does nothing on tablets", 694.)
            .did(Plan, 3., &[(0., "The button waits for a mouse")])
            .did(Build, 9., &[(0., "It listens to touch as well")])
            .did(Check, 3., &[(0., "All tests pass")])
            .did(Review, 5., &[(0., "Reviewed, no remarks")])
            .did(Ci, 5., &[(0., "Opened pull request 1180")])
            .did(Merge, 1., &[(0., "Merged")])
            .gave(1180, "The wish list button works with touch, and says when something was added.", &[
                ("web/product/wish.tsx", 12, 7),
                ("tests/wish.test.ts", 19, 0),
            ]),
    ]
}
