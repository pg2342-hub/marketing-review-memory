import json
import unittest

import review


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.cases = review.load_cases()
        self.by_id = {c["id"]: c for c in self.cases}

    def test_case_counts(self):
        self.assertEqual(len(self.cases), 35)
        self.assertEqual(sum(c["source"] == "fdic_letter" for c in self.cases), 31)

    def test_memory_never_holds_same_or_later_letters(self):
        for c in self.cases:
            for m in review.memory_for(c, self.cases):
                self.assertNotEqual(m["id"], c["id"])
                if c["date"] != "synthetic":
                    self.assertLess(m["date"], c["date"])

    def test_first_letter_starts_with_empty_memory(self):
        self.assertEqual(review.memory_for(self.by_id["CN-1"], self.cases), [])

    def test_retrieval_returns_only_memory_items(self):
        c = self.by_id["RC-1"]
        mem = review.memory_for(c, self.cases)
        ids = {m["id"] for m in mem}
        for p in review.retrieve(c["quote"], mem):
            self.assertIn(p["id"], ids)

    def test_labels_use_known_categories(self):
        for c in self.cases:
            for lab in c["labels"]:
                self.assertIn(lab, review.CATEGORIES)


class SessionTests(unittest.TestCase):
    def test_partner_file_puts_same_company_first_and_never_later_claims(self):
        cases = review.load_cases()
        by_id = {c["id"]: c for c in cases}
        prec = review.session_precedents(by_id["RC-5"], cases)
        same = [p["id"] for p in prec if p.get("same_partner")]
        self.assertEqual(same, ["RC-1", "RC-2", "RC-3", "RC-4"])
        self.assertTrue(all(p["same_partner"] for p in prec[: len(same)]))
        self.assertNotIn("RC-6", [p["id"] for p in prec])

    def test_session_requests_skip_first_claim_of_each_letter(self):
        ids = [cid for cid, _ in review.session_requests(review.load_cases())]
        self.assertNotIn("ses-RC-1", ids)
        self.assertIn("ses-RC-5", ids)
        self.assertEqual(len(ids), 22)


class AmendedTests(unittest.TestCase):
    def test_a_case_never_sees_its_own_override(self):
        r = dict(review.amended_requests(review.load_cases()))
        self.assertNotIn("OVR-1", r["amd-RC-2"]["messages"][0]["content"])
        self.assertIn("OVR-1", r["amd-RC-5"]["messages"][0]["content"])
        self.assertIn("Standard amended", r["amd-RC-5"]["system"][0]["text"])


class GradeTests(unittest.TestCase):
    def pk(self, rec, cats):
        return {"recommendation": rec, "categories": cats, "issues": [], "precedents_used": [], "suggested_rewrite": "", "reviewer_question": ""}

    def test_violation_needs_every_labeled_reason(self):
        case = {"expected": "send_back", "labels": ["R1", "R2"]}
        self.assertFalse(review.grade_packet(case, self.pk("send_back", ["R1"]))["ok"])
        self.assertTrue(review.grade_packet(case, self.pk("send_back", ["R1", "R2", "R4"]))["ok"])

    def test_approving_a_violation_fails(self):
        case = {"expected": "send_back", "labels": ["R1"]}
        self.assertFalse(review.grade_packet(case, self.pk("approve", ["R1"]))["ok"])

    def test_control_must_be_approved(self):
        case = {"expected": "approve", "labels": []}
        self.assertTrue(review.grade_packet(case, self.pk("approve", []))["ok"])
        self.assertFalse(review.grade_packet(case, self.pk("send_back", ["R6"]))["ok"])

    def test_missing_packet_fails(self):
        self.assertFalse(review.grade_packet({"expected": "send_back", "labels": ["R1"]}, None)["ok"])

    def test_requests_are_built_without_network(self):
        reqs = review.main_requests(review.load_cases())
        self.assertEqual(len(reqs), 70)
        p = dict(reqs)["mem-RC-1"]
        self.assertIn("Past reviewer decisions", p["messages"][0]["content"])
        self.assertNotIn("Past reviewer decisions", dict(reqs)["cold-RC-1"]["messages"][0]["content"])
        json.dumps(p)


if __name__ == "__main__":
    unittest.main()
