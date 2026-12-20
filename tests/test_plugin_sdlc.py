"""The generic sdlc plugin (plugins/sdlc), checked on its files alone: it moves to the engine (docs/MULTI-ORG.md).

An engine test: it reads nothing of a content repo. tests/test_plugin.py holds the checks that read the org's own
plugin, its house style and its config.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "sdlc"  # generic: every role and the SDLC skills, naming no org
AGENTS = sorted((PLUGIN / "agents").glob("*.md"))
SDLC_SKILLS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))
READ_ONLY = {"orchestrator", "interrogator", "security-reviewer", "release-captain", "design-reviewer"}
RUNS_CODE = {"implementer", "test-writer", "test-optimizer", "interrogator", "security-reviewer", "design-reviewer"}
# Frontmatter keys Claude Code reads, for subagents and for skills.
AGENT_KEYS = {"name", "description", "tools", "disallowedTools", "model", "maxTurns", "color", "permissionMode",
              "skills", "mcpServers", "hooks", "memory", "effort", "background", "isolation"}
SKILL_KEYS = {"name", "description", "argument-hint", "allowed-tools", "model", "disable-model-invocation",
              "user-invocable", "context", "agent", "hooks", "effort", "paths", "shell", "when_to_use"}


def frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text()
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    assert m, f"{path}: no frontmatter"
    meta = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        # This reader takes one line per key; a block scalar would read as its indicator.
        assert value not in (">", ">-", "|", "|-") and not line.startswith(" "), f"{path}: multi-line `{key}`"
        meta[key.strip()] = value
    return meta, m.group(2)


def sdlc_text(*skills: str) -> str:
    return "\n".join((PLUGIN / "skills" / s / "SKILL.md").read_text() for s in skills)


class SkillsTest(unittest.TestCase):
    """What the SDLC skills promise, on their own files."""

    def test_ship_dispatches_every_role(self):
        body = (PLUGIN / "skills" / "ship" / "SKILL.md").read_text()
        dispatched = set(re.findall(r"(?:[Dd]ispatch|[Uu]se) \*\*([a-z-]+)\*\*", body))
        self.assertEqual(dispatched, {p.stem for p in AGENTS})

    def test_ship_reviews_committed_work_and_ends_at_an_open_pr(self):
        body = (PLUGIN / "skills" / "ship" / "SKILL.md").read_text()
        invariants, steps = body.split("## Steps")
        self.assertIn("Commit the work on your branch before every review dispatch", invariants)
        self.assertIn("`git diff HEAD`", invariants)
        self.assertIn("three rounds", invariants)
        order = [steps.index(p) for p in ("Dispatch **business-analyst**", "`okt get house-style`",
                                          "follow the mockup skill it names", "wait for their pick",
                                          "Dispatch **implementer**", "dispatch **interrogator**",
                                          "dispatch **design-reviewer**", "gh pr create", "`steward` skill",
                                          "dispatch **test-optimizer**", "a human merges")]
        self.assertEqual(order, sorted(order))

    def test_the_review_skill_starts_from_a_clean_tree(self):
        body = (PLUGIN / "skills" / "review" / "SKILL.md").read_text()
        self.assertLess(body.index("commit any uncommitted work"), body.index("Dispatch **sdlc:interrogator**"))

    def test_force_is_lease_only_and_own_branch_only(self):
        body = (PLUGIN / "skills" / "steward" / "SKILL.md").read_text()
        self.assertIn("`--force-with-lease` is the only force allowed", body)
        self.assertIn("Never rebase or force-push a branch someone else may have pulled", body)

    def test_the_plugin_defers_to_the_working_agreement_on_commits(self):
        self.assertIn("the org's commit convention", sdlc_text("ship", "task-intake", "review"))
        self.assertIn("--force-with-lease", sdlc_text("ship", "steward"))

    def test_okt_standard_renames_exactly_the_plugins_skills_and_roles(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from okt_lib import standard
        self.assertEqual(set(standard.SDLC_SKILLS), {p.parent.name for p in SDLC_SKILLS})
        self.assertEqual(set(standard.SDLC_ROLES), {p.stem for p in AGENTS})


class RolesTest(unittest.TestCase):
    def test_the_role_set(self):
        self.assertEqual({p.stem for p in AGENTS}, READ_ONLY | {"business-analyst", "product-manager", "implementer",
                                                                 "test-writer", "test-optimizer"})

    def test_each_role_is_complete(self):
        for path in AGENTS:
            with self.subTest(role=path.stem):
                meta, body = frontmatter(path)
                self.assertEqual(meta["name"], path.stem)
                self.assertLessEqual(set(meta), AGENT_KEYS)
                for key in ("description", "tools", "model", "maxTurns"):
                    self.assertTrue(meta.get(key), f"missing {key}")
                self.assertIn("You start cold", body)
                self.assertRegex(body, r"Budget: about \d+ tool calls")

    def test_read_only_roles_get_no_write_tools_and_say_what_bash_means(self):
        for path in AGENTS:
            meta, body = frontmatter(path)
            tools = {t.strip() for t in meta["tools"].split(",")}
            with self.subTest(role=path.stem):
                if path.stem in READ_ONLY:
                    self.assertFalse(tools & {"Edit", "Write", "NotebookEdit"})
                    self.assertIn("only this instruction stops you writing", body)
                else:
                    self.assertIn("Edit", tools)

    def test_reviewers_never_run_below_the_builders(self):
        rank = {"haiku": 0, "sonnet": 1, "opus": 2}
        models = {p.stem: frontmatter(p)[0]["model"] for p in AGENTS}
        for role, model in models.items():
            self.assertIn(model, rank, f"{role}: pin a named model so the order can be checked")
        for reviewer in ("interrogator", "security-reviewer", "release-captain", "design-reviewer"):
            for builder in ("implementer", "test-writer", "test-optimizer"):
                self.assertGreaterEqual(rank[models[reviewer]], rank[models[builder]], f"{reviewer} < {builder}")

    def test_every_role_that_runs_code_carries_the_safety_rules(self):
        for path in AGENTS:
            if path.stem in RUNS_CODE:
                body = frontmatter(path)[1]
                with self.subTest(role=path.stem):
                    for rule in ("decoys", "never before its guard exists", "throwaway copy", "PID"):
                        self.assertIn(rule, body)

    def test_roles_that_create_a_spec_can_write_one(self):
        for role in ("business-analyst", "product-manager"):
            tools = frontmatter(PLUGIN / "agents" / f"{role}.md")[0]["tools"]
            self.assertIn("Write", tools)


class TestSpeedTest(unittest.TestCase):
    """The test-optimizer may make tests faster, never weaker, and whoever dispatches it checks its claims. CI's test
    budget step is the one judge of the budget, and its failure is what dispatches the optimizer.

    The lines that hold those promises are pinned whole: rewording one is a change to this test, which a reviewer
    sees. A new line in a pinned section fails too."""

    ROLE = PLUGIN / "agents" / "test-optimizer.md"
    SKILL = PLUGIN / "skills" / "optimize-tests" / "SKILL.md"

    def section(self, path: Path, heading: str) -> list[str]:
        """The non-empty lines under a heading, up to the next one of the same level."""
        body = path.read_text().split(heading + "\n", 1)[1]
        level = heading.split(" ", 1)[0]
        body = re.split(rf"\n{level} ", body, maxsplit=1)[0]
        return [line for line in body.splitlines() if line.strip()]

    def line(self, path: Path, start: str) -> str:
        return next(line for line in path.read_text().splitlines() if line.startswith(start))

    def test_the_role_measures_then_edits_then_proves(self):
        role = self.ROLE.read_text()
        headings = ["## 1. Measure before you touch anything", "## 2. What you may change: test files in your file set",
                    "## 3. What only the human decides: write it up as a proposal", "## 4. Never",
                    "## 5. Show that nothing was lost"]
        order = [role.index(h) for h in headings]
        self.assertEqual(order, sorted(order))

    def test_the_role_may_change_four_things_and_only_in_its_file_set(self):
        lines = self.section(self.ROLE, "## 2. What you may change: test files in your file set")
        self.assertEqual([re.match(r"- \*\*([^*]+):\*\*", l).group(1) for l in lines[:-1]],
                         ["Waiting", "Setup", "Processes", "Flaky tests"])
        self.assertIn("allowed only where another test in the same tier still exercises the real timing.", lines[0])
        self.assertEqual(lines[-1], "Anything outside your file set (a shared fixture module, another tier's files, "
                                    "production code) is reported, never edited: other agents may own it.")

    def test_what_reduces_proof_is_left_to_the_human(self):
        lines = self.section(self.ROLE, "## 3. What only the human decides: write it up as a proposal")
        self.assertEqual(lines[0], "Each proposal says what would change, the time it saves, and the evidence that "
                                   "nothing is lost.")
        self.assertEqual([l.split("**")[1] for l in lines[1:]],
                         ["Removing or merging a test.", "Moving a test out of the tier.", "Production code",
                          "Test configuration, CI workflows and dependencies"])

    def test_the_nevers_are_exactly_these(self):
        self.assertEqual(self.section(self.ROLE, "## 4. Never"), [
            "- Delete, skip or weaken a test or an assertion, widen a tolerance, or loosen a check.",
            "- Replace any real dependency (a database, a server, a subprocess, a file system, a network service, "
            "a queue, a browser) with a fake or a mock.",
            "- Exclude a test through configuration, markers, deselection or collection hooks.",
            "- Add a retry, a longer sleep or a skip to a flaky test.",
            "- Raise the time budget, or change what a tier includes.",
        ])

    def test_the_evidence_is_exactly_this(self):
        self.assertEqual(self.section(self.ROLE, "## 5. Show that nothing was lost")[1:6], [
            "- **Tests:** the same test IDs as the baseline, run in the same tier.",
            "- **Coverage:** line and branch coverage did not drop for any production file, or the report says the "
            "repo has no coverage tool.",
            "- **Time:** the median of three runs before and after, per file you changed, and the tier's total "
            "against the target.",
            "- **Stability:** the changed files pass three runs in a row, and in random order where the repo already "
            "has the tooling for it.",
            "- **A flaky test you fixed:** a test that forces the failing condition every time, and fails on the old "
            "code. Where no such test is possible, a test that failed about 1 run in N passes 3N runs in a row.",
        ])

    def test_the_conductor_checks_against_its_own_baseline(self):
        self.assertIn("That step is the one judge of the budget: a laptop's wall clock is too noisy for a limit, so "
                      "nothing predicts it locally. The optimizer's target is the budget.",
                      self.section(self.SKILL, "## The budget")[0])
        self.assertEqual(self.section(self.SKILL, "## The baseline"), [
            "Record it after committing your branch and before any dispatch: the list of test IDs and the tier each "
            "runs in, line and branch coverage per production file if the repo has a coverage tool, and your "
            "branch's local time. The optimizer's claims are checked against it, never against its own report."])
        self.assertEqual(self.line(self.SKILL, "4. "),
                         "4. **Verify it yourself.** Run `make check`. Against the baseline: the same test IDs in the "
                         "same tier, coverage not lower for any production file, and the tier faster by your own three "
                         "runs. Any change outside the role's file set goes back to it, or to the human. A claim you "
                         "can't reproduce is reported as unverified.")
        self.assertIn("One optimizer at a time", self.line(self.SKILL, "3. **Dispatch test-optimizer**"))
        steps = self.SKILL.read_text().split("## Steps", 1)[1]
        order = [steps.index(p) for p in ("Dispatch test-optimizer", "Verify it yourself", "run the `review` skill",
                                          "Open the PR", "A human merges")]
        self.assertEqual(order, sorted(order))

    def test_a_failing_ci_budget_step_dispatches_the_optimizer_through_the_steward(self):
        steward = PLUGIN / "skills" / "steward" / "SKILL.md"
        self.assertEqual(self.line(steward, "   - **The test budget step**"),
                         "   - **The test budget step** fails when the fast tier ran longer on CI than the budget the "
                         "repo's AGENTS.md states. Follow the `optimize-tests` skill on this branch: record the baseline, "
                         "dispatch **sdlc:test-optimizer** with the test files this PR added or touched as its file set "
                         "and the budget as its target, and verify it as that skill's step 4 says. CI's next run of the "
                         "step is the verdict.")
        self.assertEqual(self.line(steward, "     Stop and ask the human instead"),
                         "     Stop and ask the human instead, with the measurements (the tier's CI time on the base "
                         "branch and on each of this PR's runs, and its slowest files), when the PR touched no tests, "
                         "when the slowdown is outside the test files it added or touched, or after two optimizer "
                         "attempts on this PR. Count them as the commits on the PR branch whose subject carries "
                         "`(test-optimizer)`: `git log --format=%s origin/<base>..HEAD | grep -cF '(test-optimizer)'`.")
        self.assertEqual(self.line(self.SKILL, "6. "),
                         "6. **Open the PR**, or push to the one being stewarded, with this attempt as one commit in the "
                         "org's commit convention (working agreement) whose subject carries the scope `(test-optimizer)`, "
                         "which is how the steward counts attempts. Its message holds the budget step's result on CI, "
                         "before and after times on CI and locally, the coverage comparison, and the optimizer's "
                         "proposals (removals, merges, tier moves, production, config, CI and dependency changes) with "
                         "their evidence, for the human to decide. Then use the `steward` skill until it is green. A "
                         "human merges.")
        # The steward's fixes go through review before every push, and review looks for lost proof.
        self.assertIn("goes through the `review` skill first", steward.read_text())
        self.assertIn("if a **sdlc:test-optimizer** changed tests in the diff (the `steward` skill dispatches it when "
                      "CI's test budget step fails), tell the interrogator to check above all that no test proves less "
                      "than it did.", (PLUGIN / "skills" / "review" / "SKILL.md").read_text())
        self.assertIn("When CI's test budget step fails, it has you dispatch **test-optimizer** through the "
                      "`optimize-tests` skill.", self.line(PLUGIN / "skills" / "ship" / "SKILL.md", "13. **Steward it.**"))

    def test_nothing_predicts_the_budget_before_ci(self):
        """The budget has one source, the CI step: no skill projects a local time onto CI or runs the optimizer
        before review on a prediction."""
        examined = 0
        for path in sorted(PLUGIN.rglob("*.md")):
            examined += 1
            text = path.read_text()
            with self.subTest(file=str(path.relative_to(PLUGIN))):
                for word in ("budget check", "Projected", "projected", "project the", "over budget"):
                    self.assertNotIn(word, text)
        self.assertGreaterEqual(examined, 16)
        self.assertNotIn("budget", (PLUGIN / "skills" / "task-intake" / "SKILL.md").read_text().split("8. ")[0])


if __name__ == "__main__":
    unittest.main()
