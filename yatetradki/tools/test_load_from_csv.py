from os.path import join
from tempfile import TemporaryDirectory
from unittest import TestCase

from yatetradki.tools.load_from_csv import escape, read_rows


FIELDS = ['Word', 'Example', 'Description', 'Summary']


def rows_of(content):
    with TemporaryDirectory() as tmp:
        path = join(tmp, 'cards.tsv')
        with open(path, 'w', encoding='utf8') as f:
            f.write(content)
        return read_rows(path, FIELDS)


class TestReadRows(TestCase):
    def test_header_with_tags(self):
        rows, tags = rows_of('Word\tExample\tDescription\tSummary\tTags\nw\te\td\ts\tsrc::a src::b\n')
        self.assertEqual(rows, [['w', 'e', 'd', 's', 'src::a src::b']])
        self.assertEqual(tags, 4)

    def test_header_without_tags(self):
        rows, tags = rows_of('Word\tExample\tDescription\tSummary\nw\te\td\ts\n')
        self.assertEqual(rows, [['w', 'e', 'd', 's']])
        self.assertIsNone(tags)

    def test_headerless(self):
        rows, tags = rows_of('w\te\td\ts\n')
        self.assertEqual(rows, [['w', 'e', 'd', 's']])
        self.assertIsNone(tags)

    def test_quoted_field(self):
        rows, _ = rows_of('w\te\td\t"say ""hi""\tnow"\n')
        self.assertEqual(rows, [['w', 'e', 'd', 'say "hi"\tnow']])


class TestEscape(TestCase):
    def test_wildcards_and_quotes(self):
        self.assertEqual(escape('* a_b "q" \\'), '\\* a\\_b \\"q\\" \\\\')
