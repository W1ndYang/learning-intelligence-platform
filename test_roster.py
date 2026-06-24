import tempfile
import unittest
from pathlib import Path

from roster import read_roster


PROJECT_DIR = Path(__file__).resolve().parent


class RosterTests(unittest.TestCase):
    def test_csv_preserves_student_number_and_chinese_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "roster.csv"
            path.write_text(
                "人员类型,机构编号,姓名,状态,可处理新群,"
                "飞书OpenID（可选）,备注\n"
                "学生,0001,学生甲,在读,否,,\n"
                "教学老师,T001,老师甲,在职,否,,\n"
                "教务,A001,教务甲,启用,是,ou_admin,\n",
                encoding="utf-8-sig",
            )
            rows, digest = read_roster(path)
            self.assertEqual(rows[0]["organization_id"], "0001")
            self.assertEqual(rows[0]["person_type"], "student")
            self.assertTrue(rows[2]["can_handle_new_groups"])
            self.assertEqual(len(digest), 64)

    def test_xlsx_template_is_readable(self) -> None:
        path = (
            PROJECT_DIR
            / "outputs"
            / "center-db-phase1"
            / "名册模板.xlsx"
        )
        self.assertTrue(path.exists())
        rows, _digest = read_roster(path)
        self.assertEqual(rows[0]["organization_id"], "0001")
        self.assertEqual(rows[2]["person_type"], "academic_admin")

    def test_missing_header_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.csv"
            path.write_text(
                "人员类型,机构编号,姓名\n学生,0001,学生甲\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                read_roster(path)


if __name__ == "__main__":
    unittest.main()
