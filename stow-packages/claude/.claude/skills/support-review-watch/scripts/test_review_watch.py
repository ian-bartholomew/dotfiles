"""Tests for review_watch.py. Run: python3 -m unittest discover -s <scripts-dir>"""
import json
import os
import tempfile
import unittest

import review_watch as rw

NOW = 1796250000.0

PAGE = """Channel: #fes-platform-support (C06PUG6V6NT)

=== Message from Alice Example <alice@example.com> (U0000000001) at 2026-12-02 12:31:12 PST ===
Message TS: 1796243472.934989
> I can't access the workflow anymore
> Thread: 6 replies (latest: 2026-12-02 12:38:26 PST)
> Reactions: general-question (1), eyes (1)

=== Message from Bob Example <bob@example.com> (U0000000002) at 2026-12-02 11:46:00 PST ===
Message TS: 1796240760.970279
> RFR <https://github.com/acme/config-ops/pull/687|github.com/acme/config-ops/pull/687>
> Thread: 1 replies (latest: 2026-12-02 11:46:01 PST)
> Reactions: review (1), eyes (1)

=== Message from Carol Example <carol@example.com> (U0000000003) at 2026-12-02 10:42:14 PST ===
Message TS: 1796236934.023969
> could I get a review on these two PRs
> • tf - <https://github.com/acme/app-terraform/pull/3879|github.com/acme/app-terraform/pull/3879>
> • config - <https://github.com/acme/config-ops/pull/674|github.com/acme/config-ops/pull/674>
> Reactions: review (1)
> App notification from App (https://github.com/acme/app-terraform/pull/3879): #3879 feat: add queue

=== Message from Dan Example <dan@example.com> (U0000000004) at 2026-12-02 09:57:57 PST ===
Message TS: 1796234277.890119
> Need approval on this deployment <https://github.com/acme/helloworld/actions/runs/46934506290>
> Reactions: review (1)

=== Message from Erin Example <erin@example.com> (U0000000005) at 2026-12-02 08:51:12 PST ===
Message TS: 1796230272.736909
> approve the applies
> • dev: <https://github.com/acme/app-terraform/actions/runs/46522575886/job/142755987876|dev>
> Reactions: review (1), eyes (1)

=== Message from Fay Example <fay@example.com> (U0000000006) at 2026-12-02 07:46:54 PST ===
Message TS: 1796226414.910199
> could someone review <https://github.com/acme/app-terraform/pull/3926|this PR>?
> Reactions: review (1), eyes (1), pr_approved (1)

=== Message from Gus Example <gus@example.com> (U0000000007) at 2026-12-02 07:17:04 PST ===
Message TS: 1796224624.020979
> Bumping this one
> Reactions: review (1), white_check_mark (1)

=== Message from Hal Example <hal@example.com> (U0000000008) at 2026-12-02 06:38:51 PST ===
Message TS: 1796222331.547939
> bumping this guy <https://acme.slack.com/archives/C06PUG6V6NT/p1796152260966069|link>
> Reactions: review (1), +1::skin-tone-2 (2)
> Forwarded message from Hal Example (https://acme.slack.com/archives/C06PUG6V6NT/p1796152260966069): another one rfr <https://github.com/acme/app-terraform/pull/3912|github.com/acme/app-terraform/pull/3912>

=== Message from Ivy Example <ivy@example.com> (U0000000009) at 2026-12-02 06:00:00 PST ===
Message TS: 1796220000.000001
> can someone look at the kafka creds thing
> Reactions: review (1)

=== Message from Old Example <old@example.com> (U0000000010) at 2026-11-30 06:00:00 PST ===
Message TS: 1796000000.000001
> ancient <https://github.com/acme/app-terraform/pull/1|pr>
> Reactions: review (1)
"""

PRS = {
    "acme/config-ops#687": {"state": "OPEN", "headRefOid": "aaaaaaa1111", "title": "t687", "isDraft": False},
    "acme/app-terraform#3879": {"state": "OPEN", "headRefOid": "bbbbbbb2222", "title": "t3879", "isDraft": False},
    "acme/config-ops#674": {"state": "MERGED", "headRefOid": "ccccccc3333", "title": "t674", "isDraft": False},
    "acme/app-terraform#3912": {"state": "OPEN", "headRefOid": "ddddddd4444", "title": "t3912", "isDraft": False},
}
RUNS = {
    "acme/helloworld/46934506290": {"status": "waiting", "conclusion": ""},
    "acme/app-terraform/46522575886": {"status": "waiting", "conclusion": ""},
}


def fake_pr(repo, number):
    return PRS[f"{repo}#{number}"]


def fake_run(repo, run_id):
    return RUNS[f"{repo}/{run_id}"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state_path = os.path.join(self.tmp, ".state.json")

    def scan(self, backlog_mode=False):
        msgs = rw.parse_page(PAGE)
        state = rw.load_state(self.state_path)
        return rw.scan(msgs, state, NOW, fake_pr, fake_run, backlog_mode=backlog_mode)


class TestParse(unittest.TestCase):
    def test_parses_messages(self):
        msgs = rw.parse_page(PAGE)
        self.assertEqual(len(msgs), 10)
        bob = msgs[1]
        self.assertEqual(bob["ts"], "1796240760.970279")
        self.assertEqual(bob["author"], "Bob Example")
        self.assertEqual(bob["reactions"], {"review", "eyes"})

    def test_skin_tone_reaction(self):
        hal = rw.parse_page(PAGE)[7]
        self.assertIn("+1::skin-tone-2", hal["reactions"])

    def test_json_wrapped_page(self):
        wrapped = json.dumps({"messages": PAGE, "pagination_info": "none"})
        self.assertEqual(len(rw.parse_page(wrapped)), 10)

    def test_links_deduped_and_forwarded(self):
        msgs = rw.parse_page(PAGE)
        self.assertEqual(rw.extract_links(msgs[2]["text"]), [
            ("pr", "acme/app-terraform", "3879"),
            ("pr", "acme/config-ops", "674"),
        ])
        self.assertEqual(rw.extract_links(msgs[7]["text"]), [("pr", "acme/app-terraform", "3912")])

    def test_run_link_with_job_suffix(self):
        msgs = rw.parse_page(PAGE)
        self.assertEqual(rw.extract_links(msgs[4]["text"]), [("run", "acme/app-terraform", "46522575886")])

    def test_permalink(self):
        self.assertEqual(
            rw.permalink("1796240760.970279"),
            "https://betfanatics.enterprise.slack.com/archives/C06PUG6V6NT/p1796240760970279",
        )


class TestBacklog(Base):
    def test_backlog_returns_pick_list_not_dispatch(self):
        out = self.scan(backlog_mode=True)
        self.assertTrue(out["pick_list"])
        self.assertEqual(out["dispatch"], [])
        tokens = [i["token"] for i in out["backlog"]]
        self.assertEqual(tokens, [
            "msg:1796220000.000001",
            "pr:acme/app-terraform#3912@ddddddd4444",
            "run:acme/app-terraform/46522575886",
            "run:acme/helloworld/46934506290",
            "pr:acme/app-terraform#3879@bbbbbbb2222",
            "pr:acme/config-ops#687@aaaaaaa1111",
        ])

    def test_filters(self):
        tokens = " ".join(i["token"] for i in self.scan(backlog_mode=True)["backlog"])
        self.assertNotIn("3926", tokens)  # done reaction
        self.assertNotIn("1796224624", tokens)  # white_check_mark
        self.assertNotIn("674", tokens)  # merged
        self.assertNotIn("#1@", tokens)  # outside 24h window
        self.assertNotIn("1796243472", tokens)  # no :review:

    def test_item_fields(self):
        items = {i["token"]: i for i in self.scan(backlog_mode=True)["backlog"]}
        pr = items["pr:acme/config-ops#687@aaaaaaa1111"]
        self.assertEqual(pr["kind"], "pr")
        self.assertTrue(pr["eyes"])
        self.assertEqual(pr["url"], "https://github.com/acme/config-ops/pull/687")
        self.assertEqual(pr["reason"], "new")
        self.assertEqual(items["run:acme/app-terraform/46522575886"]["kind"], "tf_run")
        self.assertEqual(items["run:acme/helloworld/46934506290"]["kind"], "other_run")
        self.assertEqual(items["msg:1796220000.000001"]["kind"], "none")


class TestSteadyState(Base):
    def setUp(self):
        super().setUp()
        rw.init_state(self.state_path)

    def test_dispatch_capped_oldest_first_and_notices_split(self):
        out = self.scan()
        self.assertFalse(out["pick_list"])
        self.assertEqual([i["token"] for i in out["dispatch"]], [
            "pr:acme/app-terraform#3912@ddddddd4444",
            "run:acme/app-terraform/46522575886",
            "pr:acme/app-terraform#3879@bbbbbbb2222",
        ])
        self.assertEqual(out["queued"], 1)
        self.assertEqual(sorted(i["kind"] for i in out["notices"]), ["none", "other_run"])

    def test_backlog_mode_on_existing_state(self):
        rw.claim(self.state_path, "done", ["pr:acme/config-ops#687@aaaaaaa1111"], NOW)
        msgs = rw.parse_page(PAGE)
        out = rw.scan(msgs, rw.load_state(self.state_path), NOW, fake_pr, fake_run, backlog_mode=True)
        self.assertTrue(out["pick_list"])
        self.assertEqual(out["dispatch"], [])
        tokens = [i["token"] for i in out["backlog"]]
        self.assertEqual(len(tokens), 5)
        self.assertNotIn("pr:acme/config-ops#687@aaaaaaa1111", tokens)

    def test_claim_blocks_double_dispatch(self):
        first = rw.claim(self.state_path, "in_flight", ["pr:acme/app-terraform#3912@ddddddd4444"], NOW)
        second = rw.claim(self.state_path, "in_flight", ["pr:acme/app-terraform#3912@ddddddd4444"], NOW)
        self.assertEqual(first, ["pr:acme/app-terraform#3912@ddddddd4444"])
        self.assertEqual(second, [])

    def test_in_flight_uses_slots(self):
        rw.claim(self.state_path, "in_flight", [
            "pr:acme/app-terraform#3912@ddddddd4444",
            "run:acme/app-terraform/46522575886",
        ], NOW)
        out = self.scan()
        self.assertEqual(out["in_flight"], 2)
        self.assertEqual([i["token"] for i in out["dispatch"]], ["pr:acme/app-terraform#3879@bbbbbbb2222"])
        self.assertEqual(out["queued"], 1)

    def test_stale_in_flight_expires(self):
        rw.claim(self.state_path, "in_flight", ["pr:acme/app-terraform#3912@ddddddd4444"], NOW - rw.IN_FLIGHT_TTL - 1)
        out = self.scan()
        self.assertEqual(out["in_flight"], 0)
        self.assertIn("pr:acme/app-terraform#3912@ddddddd4444", [i["token"] for i in out["dispatch"]])

    def test_done_same_sha_skipped_new_sha_rereviewed(self):
        rw.claim(self.state_path, "done", ["pr:acme/config-ops#687@aaaaaaa1111"], NOW)
        out = self.scan()
        self.assertNotIn("pr:acme/config-ops#687@aaaaaaa1111", [i["token"] for i in out["dispatch"]])
        self.assertEqual(out["queued"], 0)

        PRS["acme/config-ops#687"]["headRefOid"] = "eeeeeee5555"
        try:
            rw.claim(self.state_path, "done", [
                "pr:acme/app-terraform#3912@ddddddd4444",
                "run:acme/app-terraform/46522575886",
            ], NOW)
            items = {i["token"]: i for i in self.scan()["dispatch"]}
            item = items["pr:acme/config-ops#687@eeeeeee5555"]
            self.assertEqual(item["reason"], "new-commits")
            self.assertEqual(item["last_sha"], "aaaaaaa1111")
        finally:
            PRS["acme/config-ops#687"]["headRefOid"] = "aaaaaaa1111"

    def test_completed_run_skipped(self):
        RUNS["acme/app-terraform/46522575886"]["status"] = "completed"
        try:
            tokens = [i["token"] for i in self.scan()["dispatch"]]
            self.assertNotIn("run:acme/app-terraform/46522575886", tokens)
        finally:
            RUNS["acme/app-terraform/46522575886"]["status"] = "waiting"

    def test_notice_marked_done_not_repeated(self):
        rw.claim(self.state_path, "done", ["msg:1796220000.000001", "run:acme/helloworld/46934506290"], NOW)
        self.assertEqual(self.scan()["notices"], [])

    def test_gh_error_becomes_error_item_then_backs_off(self):
        def broken_pr(repo, number):
            raise RuntimeError("gh: not found")

        msgs = rw.parse_page(PAGE)
        out = rw.scan(msgs, rw.load_state(self.state_path), NOW, broken_pr, fake_run)
        errs = [i for i in out["errors"] if i["kind"] == "pr"]
        self.assertEqual(len(errs), 4)  # 674 too: a failed lookup can't tell merged from open
        self.assertIn("gh: not found", errs[0]["error"])
        rw.claim(self.state_path, "error", [e["token"] for e in errs], NOW)
        out = rw.scan(msgs, rw.load_state(self.state_path), NOW + 60, broken_pr, fake_run)
        self.assertEqual([i for i in out["errors"] if i["kind"] == "pr"], [])


class TestReviewFixes(Base):
    def setUp(self):
        super().setUp()
        rw.init_state(self.state_path)

    def test_claim_in_flight_does_not_overwrite_done_same_sha(self):
        rw.claim(self.state_path, "done", ["pr:acme/config-ops#687@aaaaaaa1111", "run:acme/x/1"], NOW)
        again = rw.claim(self.state_path, "in_flight", ["pr:acme/config-ops#687@aaaaaaa1111", "run:acme/x/1"], NOW)
        self.assertEqual(again, [])
        self.assertEqual(
            rw.claim(self.state_path, "in_flight", ["pr:acme/config-ops#687@eeeeeee5555"], NOW),
            ["pr:acme/config-ops#687@eeeeeee5555"],
        )

    def test_error_on_done_keeps_reviewed_sha_after_backoff(self):
        rw.claim(self.state_path, "done", ["pr:acme/config-ops#687@aaaaaaa1111"], NOW)
        rw.claim(self.state_path, "error", ["pr:acme/config-ops#687"], NOW)
        later = NOW + rw.ERROR_BACKOFF + 1
        rw.claim(self.state_path, "done", [
            "pr:acme/app-terraform#3912@ddddddd4444", "run:acme/app-terraform/46522575886",
        ], later)
        out = rw.scan(rw.parse_page(PAGE), rw.load_state(self.state_path), later, fake_pr, fake_run)
        tokens = [i["token"] for i in out["dispatch"]]
        self.assertEqual(out["queued"], 0)
        self.assertNotIn("pr:acme/config-ops#687@aaaaaaa1111", tokens)

    def test_expired_in_flight_over_done_keeps_last_sha(self):
        rw.claim(self.state_path, "done", ["pr:acme/config-ops#687@0000000old"], NOW)
        rw.claim(self.state_path, "in_flight", ["pr:acme/config-ops#687@aaaaaaa1111"], NOW)
        later = NOW + rw.IN_FLIGHT_TTL + 1
        rw.claim(self.state_path, "done", [
            "pr:acme/app-terraform#3912@ddddddd4444", "run:acme/app-terraform/46522575886",
        ], later)
        items = {i["token"]: i for i in rw.scan(rw.parse_page(PAGE), rw.load_state(self.state_path), later, fake_pr, fake_run)["dispatch"]}
        item = items["pr:acme/config-ops#687@aaaaaaa1111"]
        self.assertEqual(item["reason"], "new-commits")
        self.assertEqual(item["last_sha"], "0000000old")

    def test_enterprise_and_bot_ids_split_messages(self):
        page = PAGE.replace("(U0000000002)", "(W0000000002)").replace("(U0000000003)", "(B0000000003)")
        msgs = rw.parse_page(page)
        self.assertEqual(len(msgs), 10)
        self.assertEqual(msgs[1]["author"], "Bob Example")
        self.assertEqual(rw.extract_links(msgs[1]["text"]), [("pr", "acme/config-ops", "687")])

    def test_json_escaped_slashes(self):
        wrapped = json.dumps({"messages": PAGE}).replace("/", "\\/")
        msgs = rw.parse_page(wrapped)
        self.assertEqual(rw.extract_links(msgs[1]["text"]), [("pr", "acme/config-ops", "687")])


class TestHardening(Base):
    def test_missing_state_dispatches_without_backlog_flag(self):
        out = self.scan()
        self.assertFalse(out["pick_list"])
        self.assertEqual(len(out["dispatch"]), 3)

    def test_claim_enforces_cap(self):
        rw.init_state(self.state_path)
        got = rw.claim(self.state_path, "in_flight", ["pr:a/b#1@x", "pr:a/b#2@x", "pr:a/b#3@x", "pr:a/b#4@x"], NOW)
        self.assertEqual(got, ["pr:a/b#1@x", "pr:a/b#2@x", "pr:a/b#3@x"])
        self.assertEqual(rw.claim(self.state_path, "in_flight", ["pr:a/b#5@x"], NOW), [])
        rw.claim(self.state_path, "done", ["pr:a/b#1@x"], NOW)
        self.assertEqual(rw.claim(self.state_path, "in_flight", ["pr:a/b#5@x"], NOW), ["pr:a/b#5@x"])

    def test_content_block_page(self):
        blocks = json.dumps([{"type": "text", "text": json.dumps({"messages": PAGE})}])
        self.assertEqual(len(rw.parse_page(blocks)), 10)

    def test_unparseable_page_raises(self):
        with self.assertRaises(rw.PageError):
            rw.read_page("I summarized the channel: 3 review asks, all handled.")
        with self.assertRaises(rw.PageError):
            rw.read_page(PAGE.replace("Message TS: 1796240760.970279\n", ""))

    def test_empty_result_is_fine(self):
        self.assertEqual(rw.read_page(json.dumps({"messages": "Channel: #x (C1)\n\n"})), [])

    def test_oldest_ts(self):
        self.assertEqual(rw.oldest_ts(rw.parse_page(PAGE)), "1796000000.000001")

    def test_cli_scan_out(self):
        page = os.path.join(self.tmp, "page-1.txt")
        out = os.path.join(self.tmp, "scan.json")
        with open(page, "w") as f:
            f.write("Channel: #x (C1)\n\n")
        rw.main(["--state", self.state_path, "scan", "--out", out, page])
        with open(out) as f:
            data = json.load(f)
        self.assertEqual(data["messages_parsed"], 0)

    def test_cli_scan_bad_page_exits_nonzero(self):
        page = os.path.join(self.tmp, "page-1.txt")
        with open(page, "w") as f:
            f.write("garbage")
        self.assertEqual(rw.main(["--state", self.state_path, "scan", page]), 2)


class TestSlackFailures(Base):
    def test_counter(self):
        rw.init_state(self.state_path)
        self.assertEqual(rw.slack_fail(self.state_path), 1)
        self.assertEqual(rw.slack_fail(self.state_path), 2)
        rw.slack_ok(self.state_path)
        self.assertEqual(rw.slack_fail(self.state_path), 1)


if __name__ == "__main__":
    unittest.main()
