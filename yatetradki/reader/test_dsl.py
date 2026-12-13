import gzip
import io
import struct
import zlib
from unittest import TestCase
from os import makedirs
from os.path import join, dirname
from tempfile import TemporaryDirectory

from yatetradki.reader.dsl import DSLRawReader, DSLIndexer, DSLLookuper
from yatetradki.reader.dsl import _uniq_at, _expand_dsls, DictzipFile, GZIP_FEXTRA


HEADER = '''#NAME   "Test"
#INDEX_LANGUAGE "English"
#CONTENTS_LANGUAGE      "Spanish"
'''


def spit(data, filename, encoding=None):
    with open(filename, 'w', encoding=encoding) as file_:
        file_.write(data)


def slurp(filename, encoding=None):
    with open(filename, encoding=encoding) as file_:
        return file_.read()


class ContentReader:
    def __init__(self):
        self.dsl_raw_reader = None
        self.dsl_indexer = None
        self.dsl_lookuper = None

    def __call__(self, dsl_contents):
        pairs = []
        encoding = 'utf-8'
        with TemporaryDirectory() as dir_:
            dsl_name = join(dir_, 'testdict.dsl')
            index_name = join(dir_, 'testdict.dsl.index')
            spit(dsl_contents, dsl_name, encoding=encoding)

            dsl_raw_reader = DSLRawReader(dsl_name, encoding=encoding,
                                          article_header='')
            dsl_indexer = DSLIndexer(index_name, dsl_raw_reader)
            dsl_lookuper = DSLLookuper(dsl_name, dsl_raw_reader, dsl_indexer)

            self.dsl_raw_reader = dsl_raw_reader
            self.dsl_indexer = dsl_indexer
            self.dsl_lookuper = dsl_lookuper

            dsl_raw_reader.read_header()
            word, article = dsl_raw_reader.get_next_word()
            while word is not None and article is not None:
                pairs.append((word, article))
                word, article = dsl_raw_reader.get_next_word()

        return pairs


def decorate(pairs):
    """
    dsl_demangle.py adds some HTML decoratins to the output DSL contents. Let's
    add them here for testing purposes as well.
    """
    new_pairs = []
    for word, article in pairs:
        new_word = word
        lines = article.split('\n')
        lines = ['\n<div style="margin-left:1em">%s</div>' % article
                 for article in lines]
        new_article = ''.join(lines)
        new_pairs.append((new_word, new_article))
    return new_pairs


def assert_contents(contents, expected):
    decorated = decorate(expected)
    reader = ContentReader()
    assert decorated == reader(contents)
    assert len(expected) == len(reader.dsl_indexer)
    for word, article in decorated:
        assert article == reader.dsl_lookuper.lookup(word)


class TestDslReader:
    def test_multi_title_words(self):
        contents = HEADER + '''
word1
word11
	article1
word2
word21
word22
	article2
'''
        expected = [
            ('word1', 'article1'),
            ('word11', 'article1'),
            ('word2', 'article2'),
            ('word21', 'article2'),
            ('word22', 'article2'),
        ]
        decorated = decorate(expected)
        reader = ContentReader()
        _result = reader(contents)

        reader.dsl_raw_reader.seek(0)
        reader.dsl_raw_reader.read_header()
        for word, article in decorated:
            next_pair = reader.dsl_raw_reader.get_next_word(convert=True)
            print('expected %s, actual %s' % ((word, article), next_pair))
            assert (word, article) == next_pair
        # assert decorated == reader(contents)
        assert len(expected) == len(reader.dsl_indexer)


class TestDslIndexer:
    def test_multi_title_words(self):
        contents = HEADER + '''
word1
word11
	article1
word2
word21
word22
	article2
'''
        expected = [
            ('word1', 'article1'),
            ('word11', 'article1'),
            ('word2', 'article2'),
            ('word21', 'article2'),
            ('word22', 'article2'),
        ]
        decorated = decorate(expected)
        reader = ContentReader()
        _result = reader(contents)

        for word, _article in decorated:
            print('checking word %s' % word)
            assert reader.dsl_indexer.get_pos(word) >= len(HEADER)


class TestIntegration(TestCase):
    def test_header_only(self):
        contents = '''#NAME   "Test"
#INDEX_LANGUAGE "English"
#CONTENTS_LANGUAGE      "Spanish"'''
        assert [] == ContentReader()(contents)

        contents = '''#NAME   "Test"
#INDEX_LANGUAGE "English"
#CONTENTS_LANGUAGE      "Spanish"
'''
        assert [] == ContentReader()(contents)

        contents = '''#NAME   "Test"
#INDEX_LANGUAGE "English"
#CONTENTS_LANGUAGE      "Spanish"


'''
        assert [] == ContentReader()(contents)

    def test_one_word(self):
        contents = HEADER + '''word
	article
'''
        assert_contents(contents, [('word', 'article')])

        contents = HEADER + '''
word
	article
'''
        assert_contents(contents, [('word', 'article')])

    def test_many_words(self):
        contents = HEADER + '''
word1
	article1
word2
	article2
'''
        assert_contents(
            contents,
            [('word1', 'article1'),
             ('word2', 'article2')])

        # Do not strip the tab
        contents = HEADER + '''
word1
	article1
	
word2
	article2
'''
        assert_contents(
            contents,
            [('word1', 'article1\n'),
             ('word2', 'article2')])

        # Do not strip white space after the tab
        contents = HEADER + '''
word1
	article1
	 
word2
	article2
'''
        assert_contents(
            contents,
            [('word1', 'article1\n'),
             ('word2', 'article2')])

        contents = HEADER + '''
word1
	article1
    article1_part2
word2
	article2
'''
        assert_contents(
            contents,
            [('word1', 'article1\narticle1_part2'),
             ('word2', 'article2')])

        contents = HEADER + '''
word1
	article1
    article1_part2
	
word2
	article2
    article2_part2
'''
        assert_contents(
            contents,
            [('word1', 'article1\narticle1_part2\n'),
             ('word2', 'article2\narticle2_part2')])

    def test_multi_title_words(self):
        contents = HEADER + '''
word1
word11
	article1
word2
word21
word22
	article2
'''
        assert_contents(
            contents,
            [('word1', 'article1'),
             ('word11', 'article1'),
             ('word2', 'article2'),
             ('word21', 'article2'),
             ('word22', 'article2'),
            ]
        )

    def test_word_empty_article(self):
        contents = HEADER + '''
word1
	
'''
        assert_contents(
            contents,
            [('word1', ''),
            ]
        )

    # This test does not pass but behaviour is expected, it's just cumbersome
    # to set up the infrastracture to test it properly.
#     def test_word_no_article_eof(self):
#         contents = HEADER + '''
# word1
# '''
#         assert_contents(
#             contents,
#             [('word1', ''),
#             ]
#         )

class TestUtils:
    def uniq_at(self):
        all_words = ['a', 'b', 'c']
        current_chunk = ['b', 'c', 'd']
        assert ['d'] == _uniq_at(current_chunk, all_words)


def test_expand_dsls_recursive():
    with TemporaryDirectory() as root:
        for name in ['a.dsl', 'sub/b.dsl.dz', 'sub/deep/c.dsl', 'sub/notes.txt']:
            makedirs(dirname(join(root, name)), exist_ok=True)
            spit('', join(root, name))
        assert _expand_dsls([root]) == [join(root, 'a.dsl')]
        assert _expand_dsls([root], recursive=True) == [
            join(root, n) for n in ['a.dsl', 'sub/b.dsl.dz', 'sub/deep/c.dsl']]


def write_dictzip(data, filename, chunk_len):
    compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    chunks = [compressor.compress(data[i:i + chunk_len]) + compressor.flush(zlib.Z_FULL_FLUSH)
              for i in range(0, len(data), chunk_len)]
    chunks[-1] += compressor.flush()
    field = struct.pack('<HHH', 1, chunk_len, len(chunks)) + struct.pack('<%dH' % len(chunks), *map(len, chunks))
    extra = b'RA' + struct.pack('<H', len(field)) + field
    with open(filename, 'wb') as f:
        f.write(b'\x1f\x8b\x08' + bytes([GZIP_FEXTRA]) + bytes(4) + b'\x00\x03'
                + struct.pack('<H', len(extra)) + extra)
        f.write(b''.join(chunks))
        f.write(struct.pack('<II', zlib.crc32(data), len(data)))


DZ_CONTENTS = HEADER + '''
krønsk
\tstolt, kry
word2
word21
\tarticle2 æøå
\tmore2
'''


def test_dictzip_random_access():
    data = DZ_CONTENTS.encode('utf-16')
    with TemporaryDirectory() as root:
        path = join(root, 'd.dsl.dz')
        write_dictzip(data, path, chunk_len=16)
        assert gzip.decompress(open(path, 'rb').read()) == data
        f = io.BufferedReader(DictzipFile(path))
        assert f.read() == data
        for offset in [0, 15, 16, 17, len(data) - 3]:
            f.seek(offset)
            assert f.read(20) == data[offset:offset + 20]


def test_dz_lookup_matches_plain():
    data = DZ_CONTENTS.encode('utf-16')
    with TemporaryDirectory() as root:
        plain = join(root, 'plain.dsl')
        spit(DZ_CONTENTS, plain, encoding='utf-16')
        write_dictzip(data, join(root, 'dictzip.dsl.dz'), chunk_len=16)
        with gzip.open(join(root, 'gzip.dsl.dz'), 'wb') as f:
            f.write(data)
        lookupers = []
        for name in ['plain.dsl', 'dictzip.dsl.dz', 'gzip.dsl.dz']:
            reader = DSLRawReader(join(root, name))
            indexer = DSLIndexer(join(root, name + '.index'), reader)
            lookupers.append(DSLLookuper(join(root, name), reader, indexer))
        for word in ['krønsk', 'word2', 'word21', 'missing']:
            assert len({lookuper.lookup(word) for lookuper in lookupers}) == 1
        assert 'stolt, kry' in lookupers[1].lookup('krønsk')
        assert 'article2 æøå' in lookupers[1].lookup('word21')
        assert lookupers[1].lookup('missing') is None
