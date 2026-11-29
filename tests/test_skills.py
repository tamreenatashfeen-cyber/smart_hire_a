"""Pure-function tests: skills parsing, form validation, search text, filters."""
import unittest

from app.repositories.jobs import escape_like
from app.services import job_service
from app.utils.filters import date_short, experience_label
from app.utils.skills import MAX_SKILLS, join_skills, parse_skills, split_skills


class ParseSkillsTests(unittest.TestCase):
    def test_basic_comma_list(self):
        self.assertEqual(parse_skills("Python, Flask, SQL"), ["Python", "Flask", "SQL"])

    def test_deduplicates_ignoring_case_and_keeps_first_spelling(self):
        self.assertEqual(parse_skills("Python, python, PYTHON, Flask"), ["Python", "Flask"])
        self.assertEqual(parse_skills("sql, SQL, Sql"), ["sql"])

    def test_accepts_semicolons_and_newlines(self):
        self.assertEqual(parse_skills("Python; Flask\nSQL\r\nGit"), ["Python", "Flask", "SQL", "Git"])
        self.assertEqual(parse_skills("A,B;C\nD"), ["A", "B", "C", "D"])

    def test_trims_and_collapses_inner_spaces(self):
        self.assertEqual(parse_skills("  Manual   Testing ,  Test \t Cases "),
                         ["Manual Testing", "Test Cases"])

    def test_drops_empty_entries(self):
        self.assertEqual(parse_skills(",, Python ,; ,\n\n, Flask,"), ["Python", "Flask"])

    def test_empty_and_none(self):
        self.assertEqual(parse_skills(""), [])
        self.assertEqual(parse_skills("   "), [])
        self.assertEqual(parse_skills(None), [])
        self.assertEqual(parse_skills(" , ; \n "), [])

    def test_odd_but_valid_names(self):
        self.assertEqual(parse_skills("C++, HTML/CSS, .NET, C#, Node.js"),
                         ["C++", "HTML/CSS", ".NET", "C#", "Node.js"])

    def test_split_and_join_round_trip(self):
        skills = ["Python", "HTML/CSS", "C++"]
        stored = join_skills(skills)
        self.assertEqual(stored, "Python, HTML/CSS, C++")
        self.assertEqual(split_skills(stored), skills)

    def test_split_handles_empty_values(self):
        self.assertEqual(split_skills(""), [])
        self.assertEqual(split_skills(None), [])
        self.assertEqual(split_skills(" a , ,b "), ["a", "b"])


def _form(**overrides):
    form = {
        "title": "Junior Python Developer",
        "description": "Build and maintain Flask features for our team.",
        "required_skills": "Python, Flask",
        "min_experience": "1",
    }
    form.update(overrides)
    return form


class SkillLimitTests(unittest.TestCase):
    def test_empty_skills_rejected(self):
        _, errors = job_service.validate_job_form(_form(required_skills=" , ; "))
        self.assertIn("required_skills", errors)

    def test_exactly_30_skills_accepted(self):
        text = ", ".join(f"Skill{i}" for i in range(MAX_SKILLS))
        clean, errors = job_service.validate_job_form(_form(required_skills=text))
        self.assertNotIn("required_skills", errors)
        self.assertEqual(len(split_skills(clean["required_skills"])), 30)

    def test_over_30_skills_rejected(self):
        text = ", ".join(f"Skill{i}" for i in range(MAX_SKILLS + 1))
        _, errors = job_service.validate_job_form(_form(required_skills=text))
        self.assertIn("required_skills", errors)

    def test_duplicates_do_not_count_towards_the_limit(self):
        text = ", ".join(["Python"] * 50)
        clean, errors = job_service.validate_job_form(_form(required_skills=text))
        self.assertNotIn("required_skills", errors)
        self.assertEqual(clean["required_skills"], "Python")

    def test_skill_of_40_characters_ok_41_rejected(self):
        _, errors = job_service.validate_job_form(_form(required_skills="x" * 40))
        self.assertNotIn("required_skills", errors)
        _, errors = job_service.validate_job_form(_form(required_skills="Python, " + "x" * 41))
        self.assertIn("required_skills", errors)

    def test_odd_names_survive_validation(self):
        clean, errors = job_service.validate_job_form(_form(required_skills="C++, HTML/CSS, .NET"))
        self.assertEqual(errors, {})
        self.assertEqual(clean["required_skills"], "C++, HTML/CSS, .NET")


class ExperienceTests(unittest.TestCase):
    def test_accepts_valid_values(self):
        for raw, expected in [("0", 0.0), ("0.5", 0.5), ("3", 3.0), ("50", 50.0),
                              (" 2 ", 2.0), ("1.25", 1.25), (".5", 0.5)]:
            with self.subTest(raw=raw):
                self.assertEqual(job_service.parse_experience(raw), (expected, None))

    def test_rejects_invalid_values(self):
        long_digits = "1" + "0" * 400  # float() turns this into inf
        for raw in ["-1", "-0.5", "51", "50.1", "abc", "nan", "NaN", "inf", "-inf", "Infinity",
                    "1e3", "1_0", "1,5", "--1", "1 2", long_digits]:
            with self.subTest(raw=raw):
                value, error = job_service.parse_experience(raw)
                self.assertIsNone(value)
                self.assertTrue(error)

    def test_empty_defaults_to_zero(self):
        # Our choice: an empty field means "no experience required".
        self.assertEqual(job_service.parse_experience(""), (0.0, None))
        self.assertEqual(job_service.parse_experience("   "), (0.0, None))
        self.assertEqual(job_service.parse_experience(None), (0.0, None))

    def test_form_validation_reports_experience_error(self):
        _, errors = job_service.validate_job_form(_form(min_experience="nan"))
        self.assertIn("min_experience", errors)
        clean, errors = job_service.validate_job_form(_form(min_experience=""))
        self.assertEqual(errors, {})
        self.assertEqual(clean["min_experience"], 0.0)


class FormValidationTests(unittest.TestCase):
    def test_valid_form_is_cleaned(self):
        clean, errors = job_service.validate_job_form(
            _form(title="  Junior   Python \t Developer ", required_skills="Python;python\nFlask")
        )
        self.assertEqual(errors, {})
        self.assertEqual(clean["title"], "Junior Python Developer")
        self.assertEqual(clean["required_skills"], "Python, Flask")

    def test_title_length_bounds(self):
        for title, ok in [("ab", False), ("abc", True), ("x" * 120, True), ("x" * 121, False),
                          ("   ", False), ("a  b", True)]:
            with self.subTest(title=title):
                _, errors = job_service.validate_job_form(_form(title=title))
                self.assertEqual("title" not in errors, ok)

    def test_title_whitespace_counts_after_collapsing(self):
        # Padding does not make a short title long enough: "a" + spaces is "a".
        _, errors = job_service.validate_job_form(_form(title="a" + " " * 50))
        self.assertIn("title", errors)
        # "a", spaces, "b" collapses to "a b" (3 characters), which is valid.
        clean, errors = job_service.validate_job_form(_form(title="a" + " " * 50 + "b"))
        self.assertNotIn("title", errors)
        self.assertEqual(clean["title"], "a b")

    def test_description_length_bounds_and_newlines_kept(self):
        for text, ok in [("x" * 19, False), ("x" * 20, True), ("x" * 5000, True),
                         ("x" * 5001, False), ("", False), ("   \n  ", False)]:
            with self.subTest(length=len(text)):
                _, errors = job_service.validate_job_form(_form(description=text))
                self.assertEqual("description" not in errors, ok)
        clean, _ = job_service.validate_job_form(
            _form(description="Line one of the job.\r\n\r\nLine two of the job.\r\n"))
        self.assertEqual(clean["description"], "Line one of the job.\n\nLine two of the job.")


class SearchTextTests(unittest.TestCase):
    def test_trims_and_splits_words(self):
        self.assertEqual(job_service.search_terms("  python   flask "), (["python", "flask"], "python flask"))

    def test_none_and_blank(self):
        self.assertEqual(job_service.search_terms(None), ([], ""))
        self.assertEqual(job_service.search_terms("   "), ([], ""))

    def test_at_most_five_words(self):
        words, display = job_service.search_terms("a b c d e f g")
        self.assertEqual(words, ["a", "b", "c", "d", "e"])
        self.assertEqual(display, "a b c d e")

    def test_truncated_to_100_characters(self):
        words, display = job_service.search_terms("x" * 150)
        self.assertEqual(len(display), 100)
        self.assertEqual(words, ["x" * 100])

    def test_escape_like(self):
        self.assertEqual(escape_like("100%"), "100\\%")
        self.assertEqual(escape_like("a_b"), "a\\_b")
        self.assertEqual(escape_like("a\\b"), "a\\\\b")
        self.assertEqual(escape_like("%_\\"), "\\%\\_\\\\")


class FilterTests(unittest.TestCase):
    def test_experience_label(self):
        cases = [(0, "No experience required"), (0.0, "No experience required"),
                 (None, "No experience required"), (1, "Min 1 yr"), (1.0, "Min 1 yr"),
                 (1.5, "Min 1.5 yrs"), (2, "Min 2 yrs"), (2.0, "Min 2 yrs"),
                 (0.5, "Min 0.5 yrs"), (50, "Min 50 yrs")]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(experience_label(value), expected)

    def test_date_short(self):
        self.assertEqual(date_short("2026-11-29 07:02:11"), "29 Nov 2026")
        self.assertEqual(date_short("2027-01-07 00:00:00"), "7 Jan 2027")
        self.assertEqual(date_short("2026-12-31 23:59:59"), "31 Dec 2026")

    def test_date_short_empty_values(self):
        self.assertEqual(date_short(None), "")
        self.assertEqual(date_short(""), "")
        self.assertEqual(date_short("not a date"), "")


if __name__ == "__main__":
    unittest.main()
