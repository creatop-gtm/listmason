"""The app's page, clicked through in a real browser: the things a person does with a
mouse that no test of the server alone can see. Skipped without Playwright's Chromium
(`python3.11 -m pip install playwright && python3.11 -m playwright install chromium`)."""

import contextlib
import io
import os
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from listmason import app_server, cli, updates
from tests.test_fetch import _browser_ready

ROWS = 8
SPEC = f'''name = "job"
list = "list.csv"

[sample]
rows = {ROWS}

[[column]]
name = "clean"
type = "normalize"
text = "{{{{company}}}}"
'''


@unittest.skipUnless(_browser_ready(), "Playwright or its Chromium browser is not installed")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = cls.playwright.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        home = self.dir / "lists" / "job"
        home.mkdir(parents=True)
        (home / "job.toml").write_text(SPEC, encoding="utf-8")
        (home / "list.csv").write_text("company\n" + "".join(f"Maker {i} Inc.\n" for i in range(ROWS)), encoding="utf-8")
        environment = mock.patch.dict(os.environ, {"LISTMASON_HOME": str(self.dir / "_home")})
        environment.start()
        self.addCleanup(environment.stop)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["sample", str(home / "job.toml"), "--json"]), 0)
        server = ThreadingHTTPServer(("127.0.0.1", 0), app_server._handler(self.dir))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        updates.welcomed()  # the first-time window has a test of its own
        self.page = self.browser.new_page(viewport={"width": 1300, "height": 800})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(10_000)
        self.page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
        self.cell(0).wait_for()

    def cell(self, i):
        return self.page.get_by_role("gridcell", name=f"Maker {i}", exact=True)

    def test_run_all_rows_opens_while_an_older_server_still_answers(self):
        # Right after an update the page can be new while the server behind it is not, and sends no split.
        real = app_server.full_plan
        with mock.patch.object(app_server, "full_plan", lambda *a: {k: v for k, v in real(*a).items() if k != "split"}):
            self.page.get_by_text("Run all rows").first.click()
            self.page.get_by_text("The run stops at").wait_for()

    def test_the_details_slide_in_without_moving_the_page(self):
        self.cell(0).click()
        self.page.locator(".panel").wait_for()
        self.page.keyboard.press("Space")
        self.page.locator(".panel").wait_for(state="detached")
        # The widest the page gets, frame by frame, while Space opens the details again.
        self.page.evaluate("""() => { window.__wide = new Promise((done) => { let most = 0, start = performance.now(); const look = () => {
            most = Math.max(most, document.documentElement.scrollWidth - innerWidth);
            if (performance.now() - start < 500) requestAnimationFrame(look); else done(most); }; look(); }); }""")
        self.page.keyboard.press("Space")
        self.page.locator(".panel").wait_for()
        self.assertEqual(self.page.evaluate("() => window.__wide"), 0)

    def drag(self, first, last):
        """From one row's cell to another's, aimed before the button goes down, as a hand does."""
        a, b = self.cell(first).bounding_box(), self.cell(last).bounding_box()
        x, start, end = a["x"] + 40, a["y"] + a["height"] / 2, b["y"] + b["height"] / 2
        self.page.mouse.move(x, start)
        self.page.mouse.down()
        for step in range(1, 9):
            self.page.mouse.move(x, start + (end - start) * step / 8)
            self.page.wait_for_timeout(15)
        self.page.mouse.up()
        self.page.locator(".chip.pick").wait_for()
        return self.page.locator(".chip.pick b").inner_text()

    def decided(self):
        run = app_server.workspace(self.dir)["tables"][0]["runs"][0]["id"]
        return [r["decision"] for r in app_server.run_payload(self.dir, "job", run)["rows"]]

    def assert_decided(self, expected, part=slice(None)):
        """What is on disk. The page shows a decision at once and saves it a moment later, so give the save time to land."""
        for _ in range(50):
            if self.decided()[part] == expected:
                break
            self.page.wait_for_timeout(100)
        self.assertEqual(self.decided()[part], expected)

    def test_the_first_time_window_shows_once(self):
        (self.dir / "_home" / "updates.json").unlink()
        self.page.reload()
        window = self.page.get_by_role("dialog", name="Thanks for being an early tester")
        window.wait_for()
        self.assertEqual([a.get_attribute("href") for a in window.get_by_role("link").all()],
                         ["https://github.com/creatop-gtm/listmason", "https://www.linkedin.com/in/jimmyresetar/", "https://x.com/jimmyresetar"])
        window.get_by_role("button", name="Start using ListMason").click()
        window.wait_for(state="detached")
        self.page.wait_for_timeout(300)
        self.page.reload()
        self.cell(0).wait_for()
        self.page.wait_for_timeout(500)
        self.assertEqual(window.count(), 0)

    def test_the_open_cell_keeps_its_frame_inside(self):
        self.cell(3).click()
        frame = self.cell(3).evaluate("e => { const s = getComputedStyle(e); return [s.outlineStyle, s.outlineWidth, s.outlineOffset]; }")
        self.assertEqual(frame, ["solid", "2px", "-2px"])  # further out, the next cells paint over two of its lines

    def test_a_drag_picks_the_rows_it_went_over(self):
        self.assertEqual(self.drag(1, 6), "6 cells")
        self.assertEqual(self.drag(2, 4), "3 cells")  # over an earlier pick, which goes first

    def test_several_rows_are_decided_from_the_bar_and_from_the_menu(self):
        saves = []
        self.page.on("request", lambda r: saves.append(r) if "/api/review" in r.url else None)
        self.drag(0, 4)
        self.page.locator(".chip.pick").get_by_text("Approve").click()
        self.page.get_by_text("5 rows approved").first.wait_for()
        self.assert_decided(["approve"] * 5 + [""] * 3)

        self.page.get_by_role("tab", name="Approved").click()
        self.drag(1, 3)
        self.cell(2).click(button="right")
        self.page.get_by_text("Reject these 3 rows").click()
        self.page.get_by_text("3 rows rejected").first.wait_for()
        self.assert_decided(["approve", "reject", "reject", "reject", "approve", "", "", ""])
        self.assertEqual(len(saves), 2)  # one for each click, however many rows

    def test_decisions_come_off_a_selection(self):
        bar = self.page.locator(".chip.pick")
        self.drag(0, 1)
        self.assertEqual(bar.get_by_role("button", name="Clear").count(), 0)  # nothing to take off yet
        bar.get_by_text("Approve").click()
        self.page.get_by_text("2 rows approved").first.wait_for()
        self.drag(2, 3)
        bar.get_by_text("Reject").click()
        self.page.get_by_text("2 rows rejected").first.wait_for()

        self.drag(1, 4)  # one approved, two rejected, one not reviewed
        bar.get_by_role("button", name="Clear").click()
        self.page.get_by_text("4 rows back to not reviewed").first.wait_for()
        self.assert_decided(["approve"] + [""] * 7)

        self.drag(0, 1)
        self.cell(1).click(button="right")
        self.page.get_by_text("Clear approve and reject").click()
        self.page.get_by_text("2 rows back to not reviewed").first.wait_for()
        self.assert_decided([""] * 8)

    # The three columns, left to right: company, clean, and the review.

    def press(self, *keys):
        for key in keys:
            self.page.keyboard.press(key)

    def picked(self):
        """The bar's words, "" when nothing is picked."""
        self.page.wait_for_timeout(80)
        bar = self.page.locator(".chip.pick")
        return bar.inner_text().split("\n")[0].strip() if bar.count() else ""

    def on(self):
        """The row and column the keyboard is on, counted from 0."""
        self.page.wait_for_timeout(80)
        return self.page.evaluate("""() => { const c = document.activeElement.closest('[role=gridcell]');
            return c && [+c.parentElement.getAttribute('aria-rowindex') - 2, +c.getAttribute('aria-colindex') - 2]; }""")

    def test_arrows_move_and_stop_at_the_edges(self):
        self.cell(2).click()
        self.assertEqual(self.on(), [2, 1])
        self.press("ArrowDown", "ArrowRight")
        self.assertEqual(self.on(), [3, 2])
        self.press("ArrowRight", "ArrowRight")
        self.assertEqual(self.on(), [3, 2])  # never onto "Add column"
        self.press("ControlOrMeta+ArrowUp", "ControlOrMeta+ArrowLeft", "ArrowLeft", "ArrowUp")
        self.assertEqual(self.on(), [0, 0])  # nor onto the row number or the heading
        self.press("ControlOrMeta+ArrowDown")
        self.assertEqual(self.on(), [ROWS - 1, 0])

    def test_shift_and_the_arrows_pick_in_every_direction(self):
        self.cell(3).click()
        self.press("Shift+ArrowDown", "Shift+ArrowDown")
        self.assertIn("3 cells", self.picked())
        self.press("Shift+ArrowLeft")
        self.assertIn("6 cells", self.picked())
        self.press("Shift+ArrowUp", "Shift+ArrowUp", "Shift+ArrowUp")  # back past where it began
        self.assertIn("4 cells", self.picked())
        self.press("Shift+ArrowDown", "Shift+ArrowRight")  # back to the one cell
        self.assertEqual(self.picked(), "")
        self.press("ControlOrMeta+Shift+ArrowDown")
        self.assertIn(f"{ROWS - 3} cells", self.picked())
        self.press("ArrowDown")  # letting go, and on from where it began
        self.assertEqual((self.picked(), self.on()), ("", [4, 1]))
        self.assertEqual(self.drag(1, 3), "3 cells")
        self.press("Shift+ArrowDown")  # the keys carry on from a drag
        self.assertIn("4 cells", self.picked())

    def test_whole_rows_columns_and_everything(self):
        self.cell(1).click()
        self.press("Shift+Space")
        self.assertIn("3 cells", self.picked())
        self.press("Shift+ArrowDown")
        self.assertIn("6 cells", self.picked())
        self.press("Escape", "Control+Space")
        self.assertIn(f"{ROWS} cells", self.picked())
        self.press("Shift+ArrowRight")
        self.assertIn(f"{ROWS * 2} cells", self.picked())
        self.press("ControlOrMeta+a")
        self.assertIn(f"{ROWS * 3} cells", self.picked())

        number = self.page.locator(".rn")
        number.nth(2).click()
        self.assertIn("3 cells", self.picked())
        number.nth(4).click(modifiers=["Shift"])
        self.assertIn("9 cells", self.picked())
        self.press("r")
        self.page.get_by_text("3 rows rejected").first.wait_for()
        self.assert_decided(["", "", "reject", "reject", "reject", "", "", ""])

        heading = self.page.locator(".hcell")
        heading.nth(1).click(modifiers=["Shift"])
        heading.nth(0).click(modifiers=["Shift"])
        self.assertIn(f"{ROWS * 2} cells", self.picked())
        self.press("Escape")
        heading.nth(1).click(modifiers=["Shift"])  # on its own: just that column
        self.page.locator(".chip.pick").get_by_text("in Clean").wait_for()
        self.page.locator(".menu").wait_for(state="detached")
        self.press("Shift+ArrowLeft")  # and the keyboard is there
        self.assertIn(f"{ROWS * 2} cells", self.picked())
        self.page.get_by_role("tab", name="Rejected").click()
        self.assertEqual(self.picked(), "")  # nothing stays picked that is no longer shown

    def framed(self):
        """The rows and the columns in the pick, counted from 1 on screen, and where each frame starts and ends."""
        return self.page.evaluate("""() => {
            const cells = [...document.querySelectorAll('[role=gridcell].inrange')], rows = new Set(), cols = new Set();
            const row = (c) => Number(c.closest('[role=row]').getAttribute('aria-rowindex')) - 1, col = (c) => Number(c.getAttribute('aria-colindex')) - 1;
            const at = (name, of) => [...new Set(cells.filter((c) => c.classList.contains(name)).map(of))].sort((a, b) => a - b);
            cells.forEach((c) => { rows.add(row(c)); cols.add(col(c)); });
            return { rows: [...rows].sort((a, b) => a - b), cols: [...cols].sort((a, b) => a - b), tops: at('edge-top', row), bottoms: at('edge-bottom', row), lefts: at('first', col), rights: at('last', col) };
        }""")

    def test_rows_apart_from_each_other_are_picked_one_by_one(self):
        number, more = self.page.locator(".rn"), ["ControlOrMeta"]
        number.nth(0).click()
        number.nth(6).click(modifiers=more)
        number.nth(3).click(modifiers=more)
        self.assertIn("9 cells", self.picked())
        frame = self.framed()
        self.assertEqual((frame["rows"], frame["tops"], frame["bottoms"]), ([1, 4, 7], [1, 4, 7], [1, 4, 7]))
        self.press("ControlOrMeta+c")
        self.page.get_by_text("Copied 9 cells").first.wait_for()
        number.nth(3).click(modifiers=more)  # a second click takes it out
        self.assertEqual(self.framed()["rows"], [1, 7])
        number.nth(4).click(modifiers=more)
        number.nth(5).click(modifiers=["Shift"])  # Shift goes on from the last one, and the others stay
        frame = self.framed()
        self.assertEqual((frame["rows"], frame["tops"], frame["bottoms"]), ([1, 5, 6, 7], [1, 5], [1, 7]))
        number.nth(4).click(modifiers=more)
        number.nth(5).click(modifiers=more)
        self.press("a")
        self.page.get_by_text("2 rows approved").first.wait_for()
        self.assert_decided(["approve", "", "", "", "", "", "approve", ""])

    def test_the_keys_never_fill_the_gaps_between_picked_rows(self):
        number, more = self.page.locator(".rn"), ["ControlOrMeta"]
        number.nth(0).click(modifiers=more)
        number.nth(4).click(modifiers=more)
        self.press("Shift+ArrowDown")
        self.assertEqual(self.framed()["rows"], [1, 5, 6])
        self.press("Shift+ArrowLeft")  # fewer columns, the same rows
        self.assertEqual((self.framed()["rows"], self.framed()["cols"]), ([1, 5, 6], [1, 2]))
        self.press("Shift+Space")
        self.assertEqual((self.framed()["rows"], self.framed()["cols"]), ([1, 5, 6], [1, 2, 3]))
        # Once let go of, by Escape or a click, none of them comes back.
        self.press("Escape")
        number.nth(6).click(modifiers=["Shift"])
        self.assertNotIn(1, self.framed()["rows"])
        self.press("Escape")
        number.nth(0).click(modifiers=more)
        number.nth(4).click(modifiers=more)
        number.nth(2).click()
        self.assertEqual(self.framed()["rows"], [3])
        number.nth(2).click(modifiers=more)  # the last one out
        self.assertEqual(self.picked(), "")

    def test_a_row_added_to_a_drag_keeps_its_rows(self):
        self.drag(1, 2)
        self.page.locator(".rn").nth(5).click(modifiers=["ControlOrMeta"])
        self.assertEqual((self.framed()["rows"], self.framed()["cols"]), ([2, 3, 6], [1, 2, 3]))

    def test_columns_apart_from_each_other_are_picked_one_by_one(self):
        heading, more = self.page.locator(".hcell"), ["ControlOrMeta"]
        heading.nth(0).click(modifiers=more)
        heading.nth(2).click(modifiers=more)
        self.page.locator(".menu").wait_for(state="detached")
        self.assertIn(f"{ROWS * 2} cells", self.picked())
        frame = self.framed()
        self.assertEqual((frame["cols"], frame["lefts"], frame["rights"], len(frame["rows"])), ([1, 3], [1, 3], [1, 3], ROWS))
        heading.nth(0).click(modifiers=more)
        self.assertEqual(self.framed()["cols"], [3])
        self.page.locator(".rn").nth(1).click(modifiers=more)  # a row starts a pick of its own
        self.assertEqual((self.framed()["rows"], self.framed()["cols"]), ([2], [1, 2, 3]))

    def test_a_provider_says_what_it_needs_and_costs_on_hover(self):
        self.page.get_by_role("button", name="Add column").first.click()
        self.page.locator(".popt").get_by_text("Work email", exact=True).click()
        names = self.page.locator(".step .stepname")
        names.first.wait_for()
        for said, hover in zip(names.all_inner_texts(), names.evaluate_all("(all) => all.map((e) => e.title)")):
            self.assertNotRegex(said, "(?i)plan|credits|from ")
            self.assertRegex(hover, "^From .+, (free|monthly plan|[0-9.]+ credits? a find|.+a find)$")

    def test_a_decision_shows_beside_the_row_with_the_details_open(self):
        def said(word):
            """The cells in that colour, as (row, column), both counted from 1 on screen with the number as column 0."""
            return self.page.locator(f"[role=gridcell].said-{word}").evaluate_all(
                "(all) => all.map((c) => [Number(c.closest('[role=row]').getAttribute('aria-rowindex')) - 1, Number(c.getAttribute('aria-colindex')) - 1])")
        number, more = self.page.locator(".rn"), ["ControlOrMeta"]
        self.cell(7).click()
        self.page.locator(".panel").wait_for()
        number.nth(0).click(modifiers=more)
        number.nth(2).click(modifiers=more)
        self.press("a")
        self.page.get_by_text("2 rows approved").first.wait_for()
        self.page.locator(".panel").wait_for()
        self.assertEqual(said("approve"), [[1, 0], [1, 1], [3, 0], [3, 1]])
        number.nth(1).click()
        self.press("r")
        self.page.get_by_text("1 row rejected").first.wait_for()
        self.assertEqual(said("reject"), [[2, 0], [2, 1]])
        # The mark stands where the number was, and pointing at it brings the number back.
        self.page.mouse.move(700, 700)
        self.assertEqual((number.nth(0).locator("svg").is_visible(), number.nth(0).locator("b").is_visible()), (True, False))
        number.nth(0).hover()
        self.assertEqual((number.nth(0).locator("svg").is_visible(), number.nth(0).locator("b").is_visible()), (False, True))
        # Another column first: the colour goes to that one.
        self.page.locator(".hcell").nth(0).click()
        self.page.locator(".menu").get_by_text("Hide").click()
        self.page.locator(".hcell", has_text="Company").wait_for(state="detached")
        self.assertEqual(said("reject"), [[2, 0], [2, 1]])
        self.page.get_by_role("gridcell", name="Maker 7", exact=True).click()
        self.press("ControlOrMeta+a", "c")
        self.page.locator(".said-approve").first.wait_for(state="detached")
        self.assertEqual(said("reject"), [])

    def test_p_pins_the_column_of_the_cell_and_goes_with_it(self):
        headings = lambda: [h.strip() for h in self.page.locator(".hcell .htext").all_inner_texts()]
        frozen = lambda: self.page.locator(".hcell:has(.pinmark) .htext").all_inner_texts()
        cell = self.page.get_by_role("gridcell", name="Maker 3", exact=True)
        cell.click()
        self.press("Escape")  # the details close, the keyboard stays
        self.assertEqual((headings(), frozen()), (["Company", "Clean", "Your review"], ["Company"]))
        self.press("ArrowRight", "p")
        self.page.get_by_text("Pinned Your review").first.wait_for()
        self.assertEqual((headings(), frozen()), (["Company", "Your review", "Clean"], ["Company", "Your review"]))
        self.assertEqual(self.on(), [3, 1])  # still in that column, in its new place
        self.press("p")
        self.page.get_by_text("Unpinned Your review").first.wait_for()
        self.assertEqual((headings(), frozen(), self.on()), (["Company", "Clean", "Your review"], ["Company"], [3, 2]))
        self.press("ArrowLeft", "ArrowLeft", "p", "Shift+P")
        self.assertEqual((frozen(), self.on()), ([], [3, 0]))
        # With the details open it works too, and a P typed into a note is only a letter.
        self.press("ArrowRight", "Space")
        self.page.locator(".panel").wait_for()
        self.press("p")
        self.assertEqual(frozen(), ["Clean"])
        self.page.locator(".panel textarea").first.click()
        self.press("p")
        self.assertEqual(frozen(), ["Clean"])

    def test_a_headings_menu_is_short_and_sorts_and_filters_by_that_column(self):
        def choices():
            return self.page.locator(".menu").first.get_by_role("menuitem").all_inner_texts()

        heading = self.page.locator(".hcell")
        heading.nth(1).click()
        menu = self.page.get_by_role("menu", name="Clean")
        menu.wait_for()
        self.assertEqual(choices(), ["Edit column", "Rename", "Insert left", "Insert right", "Filter by this column", "Sort by this column",
                                     "Copy every value", "Pin to the left\nP", "Hide", "Delete column"])
        self.assertTrue(menu.evaluate("m => [m, ...m.querySelectorAll('*')].every(e => e.scrollHeight <= e.clientHeight + 1 || getComputedStyle(e).overflowY === 'visible')"))
        menu.get_by_text("Sort by this column").click()
        self.page.get_by_text("Z to A").click()
        self.page.locator(".chip", has_text="Clean, Z to A").wait_for()
        self.assertIn(f"Maker {ROWS - 1}", self.page.locator(".rdg-row").first.inner_text())

        # The same by keyboard, from a list column: it has nothing to edit, so it says how it works.
        heading.nth(0).click()
        self.assertEqual(choices()[0], "How this column works")
        def down_to(name):  # once the menu has the keyboard
            self.page.wait_for_function("() => document.activeElement.getAttribute('role')?.startsWith('menu')")
            for _ in range(4):
                if self.page.evaluate("document.activeElement.textContent") == name:
                    return
                self.page.keyboard.press("ArrowDown")
                self.page.wait_for_timeout(60)
            self.assertEqual(self.page.evaluate("document.activeElement.textContent"), name)
        down_to("Filter by this column")
        self.page.keyboard.press("ArrowRight")
        self.page.wait_for_function("() => document.activeElement.textContent === 'Has a result'")
        down_to("Empty or not found")
        self.page.keyboard.press("Enter")
        self.page.get_by_text("No rows match.").wait_for()
        heading.nth(0).click()
        self.page.get_by_text("Filter by this column").click()
        self.page.get_by_role("menuitem", name="Show all rows").click()
        self.cell(0).wait_for()

    def test_a_row_is_dragged_by_its_number(self):
        number = self.page.locator(".rn")
        a, b = number.nth(1).bounding_box(), number.nth(3).bounding_box()
        self.page.mouse.move(a["x"] + 20, a["y"] + 15)
        self.page.mouse.down()
        self.page.mouse.move(a["x"] + 20, b["y"] + 15, steps=8)
        self.page.mouse.up()
        self.page.get_by_text("In your own order").wait_for()
        order = self.page.locator(".rn b").evaluate_all("all => all.map(b => b.textContent)")
        self.assertEqual(order[:4], ["2", "4", "3", "5"])
        self.assertEqual(self.picked(), "")

    def test_very_many_rows_are_asked_about_first(self):
        self.page.route("**/api/run?*", self.many)
        self.page.reload()
        self.cell(0).first.click()
        self.press("Control+Space", "a")
        self.page.get_by_text("Approve 80 rows?").wait_for()
        self.page.get_by_role("button", name="Cancel").click()
        self.assert_decided([""] * ROWS)

    def many(self, route):
        """The run ten times over, so there are enough rows to be worth a question."""
        run = route.fetch().json()
        run["rows"] = [{**r, "row": 2 + i * ROWS + j} for i in range(10) for j, r in enumerate(run["rows"])]
        route.fulfill(json=run)

    def test_the_keys_stay_with_the_table_when_the_details_close(self):
        details = self.page.locator("aside")
        close = details.get_by_role("button", name="Close")
        self.cell(2).click()
        close.click()
        self.assertEqual(details.count(), 0)
        self.assertEqual(self.on(), [2, 1])
        self.press("ArrowDown")
        self.assertEqual(self.on(), [3, 1])

        self.press("Space")
        close.wait_for()
        self.press("ArrowDown")  # the open details follow the keys
        details.get_by_text("Maker 4", exact=True).first.wait_for()
        self.press("Space")
        self.assertEqual((details.count(), self.on()), (0, [4, 1]))

        self.press("Space")
        details.get_by_role("button", name="Approve").click()  # a decision closes the details, and the keys are the table's again
        self.assertEqual((details.count(), self.on()), (0, [4, 1]))
        self.press("Space")  # opens them again; it does not press Approve once more
        close.wait_for()
        self.assert_decided(["approve"], slice(4, 5))
        details.get_by_role("button", name="Approve").click()  # taken back: the details stay
        self.assert_decided([""], slice(4, 5))
        self.assertEqual(details.count(), 1)
        self.press("Space")
        self.assertEqual((details.count(), self.on()), (0, [4, 1]))

        self.drag(5, 6)
        self.page.locator(".chip.pick").get_by_role("button", name="Let go").click()
        self.press("ArrowDown")
        self.assertEqual(self.on(), [6, 1])

    def test_the_first_key_starts_at_the_first_cell(self):
        self.press("ArrowDown")
        self.assertEqual(self.on(), [0, 0])
        self.press("ArrowDown")
        self.assertEqual(self.on(), [1, 0])

    def test_the_keys_go_on_when_a_decided_row_leaves_the_tab(self):
        def decided(expected):
            self.page.wait_for_timeout(300)
            self.assert_decided(expected)

        self.page.get_by_role("tab", name="To review").click()
        self.cell(0).click()
        self.press("Space", "a", "a", "r", "a")
        decided(["approve", "approve", "reject", "approve"] + [""] * 4)
        self.press("ArrowDown", "a")  # past Maker 4, onto Maker 5
        decided(["approve", "approve", "reject", "approve", "", "approve", "", ""])

        self.page.get_by_role("tab", name="Approved").click()
        self.cell(0).click()
        self.press("r", "c")  # each works on the row that is shown, never on the one that just left
        decided(["reject", "", "reject", "approve", "", "approve", "", ""])

    def test_a_r_and_c_decide_with_the_details_closed(self):
        self.cell(0).click()
        self.press("Space", "a")  # on to the next row by itself
        self.assertEqual(self.on(), [1, 1])
        self.press("r")
        self.assertEqual(self.on(), [2, 1])
        self.page.wait_for_timeout(300)
        self.assert_decided(["approve", "reject", ""], slice(3))
        self.press("ArrowUp", "c", "c")  # a second C has nothing to do
        self.assertEqual(self.on(), [1, 1])
        self.page.wait_for_timeout(300)
        self.assert_decided(["approve", "", ""], slice(3))
        self.press("ControlOrMeta+a", "c")
        self.page.get_by_text("8 rows back to not reviewed").first.wait_for()
        self.assert_decided([""] * ROWS)

    def test_space_opens_a_cell_and_copy_takes_it(self):
        self.page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.cell(2).click()
        self.press("Escape")
        self.assertEqual(self.page.locator("aside").count(), 0)
        self.press("ArrowDown", "ControlOrMeta+c")
        self.page.get_by_text("Copied").first.wait_for()
        self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), "Maker 3")
        self.press("Space")
        self.page.locator("aside").get_by_text("Maker 3", exact=True).first.wait_for()

    def test_a_website_is_never_taken_from_the_page_s_text(self):
        # "website" is what the column that reads a page is usually called, so it holds text, not an address.
        app_server.create_table(self.dir, "guess", "guess.csv", "company,website,domain,first_name,last_name\n"
                                "Acme,Injection moulding for medical housings. Two plants.,acme.example,Ann,Lee\n", "lists")
        app_server.create_table(self.dir, "plain", "plain.csv", "company,website\nAcme,https://www.acme.example/about\n", "lists")
        for table, wanted in (("guess", "acme.example"), ("plain", "https://www.acme.example/about")):
            with self.subTest(table):
                self.page.goto(self.page.url.split("#")[0] + f"#folder=lists&table={table}&run=")
                self.page.get_by_role("gridcell").filter(has_text="Acme").first.wait_for()
                self.page.get_by_role("button", name="Add column").first.click()
                self.page.locator("aside").get_by_text("Work email", exact=True).first.click()
                self.page.locator("aside").get_by_text("Company website", exact=False).first.wait_for()
                self.assertIn(wanted, self.page.locator("aside").inner_text())
                self.assertNotIn("Injection", self.page.locator("aside").inner_text())

    def test_web_addresses_open_in_a_new_tab(self):
        app_server.create_table(self.dir, "links", "links.csv", "company,website,company_linkedin,city,note\n"
                                "data.example,brackenfold.example,https://www.linkedin.com/company/brackenfold,St.Louis,see https://a.example now\n"
                                "Second,javascript:alert(1),,Riga,sales@second.example\n", "lists")
        browser = self.page.context
        browser.route(re.compile(r"\.example|linkedin\.com"), lambda route: route.fulfill(body="there"))
        self.page.goto(self.page.url.split("#")[0] + "#folder=lists&table=links&run=")
        self.page.get_by_role("gridcell", name="St.Louis").wait_for()
        links = self.page.locator("[role=grid] a")
        self.assertEqual(sorted(set(links.evaluate_all("all => all.map(a => a.href)"))),
                         ["https://brackenfold.example/", "https://www.linkedin.com/company/brackenfold"])  # no names, places, or scripts

        profile = self.page.get_by_role("link", name="linkedin.com/company/brackenfold")
        with browser.expect_page() as opened:
            profile.click()
        self.assertEqual(opened.value.url, "https://www.linkedin.com/company/brackenfold")
        self.assertIsNone(opened.value.evaluate("window.opener"))
        opened.value.close()
        self.assertEqual(self.page.locator("aside").count(), 0)  # the details did not open as well
        self.press("ArrowRight")
        self.assertEqual(self.on(), [0, 3])  # and the keys are on the table

        # Picking cells starts on a link as anywhere else, and opens nothing.
        box, below = profile.bounding_box(), self.page.get_by_role("gridcell", name="Riga").bounding_box()
        self.page.mouse.move(box["x"] + 20, box["y"] + 5)
        self.page.mouse.down()
        self.page.mouse.move(box["x"] + 20, below["y"] + 15, steps=6)
        self.page.mouse.move(box["x"] + 20, box["y"] + 5, steps=6)
        self.page.mouse.up()
        self.page.get_by_role("gridcell", name="Riga").click()
        profile.click(modifiers=["Shift"])
        self.assertIn("4 cells", self.picked())
        self.assertEqual(len(browser.pages), 1)

    def test_failed_and_blanked_rows_are_counted_until_they_are_decided(self):
        def trouble(route):
            run = route.fetch().json()
            for i in (1, 2, 5):
                run["rows"][i]["cells"]["clean"].update(status="error", value="", error="http 403")
            for i in (4, 6):
                run["rows"][i]["cells"]["clean"].update(value="", fields={"flags": "list"})
            route.fulfill(json=run)

        def rows():
            self.page.wait_for_timeout(100)
            return [int(n) - 2 for n in self.page.locator(".rn b").evaluate_all("all => all.map(b => b.textContent)")]

        self.page.route("**/api/run?*", trouble)
        self.page.reload()
        self.page.get_by_role("button", name="2 blanked").click()
        self.assertEqual(rows(), [4, 6])
        self.page.get_by_role("button", name="3 failed").click()
        self.assertEqual(rows(), [1, 2, 5])
        self.page.locator("[role=gridcell][aria-colindex='3']").first.click()
        self.press("r")  # a decided row leaves the count, and the key goes on to the next
        self.page.get_by_role("button", name="2 failed").wait_for()
        self.assertEqual(rows(), [2, 5])
        self.press("a")
        self.page.get_by_role("button", name="1 failed").wait_for()
        self.assert_decided(["", "reject", "approve", "", "", "", "", ""])
        self.page.get_by_role("button", name="1 failed").click()
        self.assertEqual(len(rows()), ROWS)

    def test_a_decision_that_is_not_saved_goes_back(self):
        self.page.route("**/api/review*", lambda route: route.abort())
        self.drag(0, 2)
        self.page.locator(".chip.pick").get_by_text("Approve").click()
        self.page.get_by_text("ListMason is not answering").first.wait_for()
        self.page.get_by_role("tab", name=re.compile(r"^Approved\s*0$")).wait_for()

    def test_a_list_loads_whole_or_not_at_all(self):
        def choose(name, raw):
            self.page.locator("input[type=file]").set_input_files({"name": name, "mimeType": "text/csv", "buffer": raw})

        self.page.get_by_role("button", name="New table").click()
        make = self.page.get_by_role("button", name="Make the table")
        for raw, said in (("company\nCafé Münster\n".encode("cp1252"), "is not saved as UTF-8"), (b"", "is empty"),
                          (b"company\n", "no rows"), (b"a\0b\nc\0d\n", "not a text file")):
            choose("bad.csv", raw)
            self.page.get_by_text(said).wait_for()
            self.assertTrue(make.is_disabled(), said)
        choose("makers.csv", "company;city\r\nCafé Münster;Łódź\r\n\"Semi; Colon\";Riga\r\n".encode())
        self.page.get_by_text("2 columns: company, city").wait_for()
        make.click()
        self.page.get_by_role("gridcell", name="Łódź").wait_for()
        made = next(self.dir.rglob("makers.csv"))
        self.assertEqual(made.read_bytes().decode("utf-8"), "company,city\nCafé Münster,Łódź\nSemi; Colon,Riga\n")


if __name__ == "__main__":
    unittest.main()
