import codecs
import gzip
import io
from os import makedirs, environ, pathsep
from os.path import exists, getmtime, basename, dirname, join, expanduser, expandvars, isdir, splitext
from glob import glob
import re
import struct
import zlib
import sys
import logging
import pickle
import fileinput
from argparse import ArgumentParser
from html.parser import HTMLParser
from multiprocessing import Pool

from yatetradki.reader.demangle_dsl import _clean_tags


FORMAT = '%(asctime)-15s %(levelname)s %(message)s'

SHORT_ARTICLE_LENGTH = 60
RE_SHORT_REFERENCE = re.compile(r'= (\w+)')
RE_REF_DICT = re.compile(r'\[ref dict="[^"]*"\]')
RE_A_HREF = re.compile(r'<a href="(\w+)">')
RE_SEE_OTHER = re.compile(r'^See (\w+).?$')
RUSSIAN_TRANSLATION = re.compile(u" — [\u0400-\u0500]+")
STR_MAIN_ENTRY = 'Main entry:'
STR_SEE_MAIN_ENTRY = 'See main entry: ↑'
EXAMPLES_PER_DICT = 3
MAX_ARTICLE_LEN = 100000


def _detect_encoding(head, default):
    # BOM-less codecs: tell() on the BOM-aware ones replays a Python decoder, making indexing very slow;
    # the BOM is decoded as U+FEFF and skipped by read_header
    if head.startswith(codecs.BOM_UTF8):
        return 'utf-8'
    if head.startswith(codecs.BOM_UTF16_LE):
        return 'utf-16-le'
    if head.startswith(codecs.BOM_UTF16_BE):
        return 'utf-16-be'
    if len(head) >= 2 and head[1] == 0:
        return 'utf-16-le'
    if len(head) >= 2 and head[0] == 0:
        return 'utf-16-be'
    if head:
        return 'utf-8'
    return default


GZIP_FEXTRA, GZIP_FNAME, GZIP_FCOMMENT, GZIP_FHCRC = 4, 8, 16, 2


class DictzipFile(io.RawIOBase):
    """Random-access reader for dictzip: gzip whose 'RA' extra field lists
    independently inflatable chunks, so a seek decompresses one chunk only."""

    def __init__(self, filename):
        self._file = open(filename, 'rb')
        try:
            self._read_header()
        except Exception:
            self._file.close()
            raise
        self._pos = 0
        self._cached = (None, b'')

    def _read_header(self):
        f = self._file
        header = f.read(10)
        if header[:2] != b'\x1f\x8b' or not header[3] & GZIP_FEXTRA:
            raise ValueError('not a dictzip file')
        flags = header[3]
        extra = f.read(struct.unpack('<H', f.read(2))[0])
        sizes = None
        while len(extra) >= 4:
            length = struct.unpack('<H', extra[2:4])[0]
            if extra[:2] == b'RA':
                _version, self._chunk_len, count = struct.unpack('<HHH', extra[4:10])
                sizes = struct.unpack('<%dH' % count, extra[10:10 + 2 * count])
            extra = extra[4 + length:]
        if sizes is None:
            raise ValueError('not a dictzip file')
        for flag in (GZIP_FNAME, GZIP_FCOMMENT):
            if flags & flag:
                while f.read(1) not in (b'\0', b''):
                    pass
        if flags & GZIP_FHCRC:
            f.read(2)
        self._offsets = [f.tell()]
        for size in sizes:
            self._offsets.append(self._offsets[-1] + size)
        f.seek(-4, 2)
        self._size = struct.unpack('<I', f.read(4))[0]

    def _chunk(self, index):
        if self._cached[0] != index:
            self._file.seek(self._offsets[index])
            data = self._file.read(self._offsets[index + 1] - self._offsets[index])
            self._cached = (index, zlib.decompressobj(-zlib.MAX_WBITS).decompress(data))
        return self._cached[1]

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=0):
        base = {0: 0, 1: self._pos, 2: self._size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def readinto(self, buffer):
        if self._pos >= self._size:
            return 0
        index, skip = divmod(self._pos, self._chunk_len)
        data = self._chunk(index)[skip:skip + len(buffer)]
        buffer[:len(data)] = data
        self._pos += len(data)
        return len(data)

    def close(self):
        self._file.close()
        super().close()


def _open_binary(filename):
    if not filename.endswith('.dz'):
        return open(filename, 'rb')
    try:
        return io.BufferedReader(DictzipFile(filename))
    except ValueError:
        with gzip.open(filename, 'rb') as f:
            return io.BytesIO(f.read())


class DSLRawReader(object):
    def __init__(self, filename, encoding='utf-16',
                 article_header='<meta charset="utf-8">'):
        self._filename = filename
        self._article_header = [article_header]

        # Positions are byte offsets tracked here: TextIOWrapper.tell() replays the decoder
        # on every call, which made indexing large dictionaries take minutes.
        binary = _open_binary(filename)
        self._encoding = _detect_encoding(binary.read(4), encoding)
        binary.seek(0)
        self._file = io.TextIOWrapper(binary, encoding=self._encoding, newline='')
        self._pos = 0

    def __repr__(self):
        return '%s(%s)' % (self.__class__, self._filename)

    @property
    def filename(self):
        return self._filename

    def tell(self):
        return self._pos

    def seek(self, offset, from_what=0):
        self._pos = self._file.seek(offset, from_what)
        return self._pos

    def _readline(self):
        line = self._file.readline()
        self._pos += len(line.encode(self._encoding))
        return line

    def __len__(self):
        pos = self.tell()
        self.seek(0, 2)
        size = self.tell()
        self.seek(pos)
        return size

    def read_header(self):
        while True:
            pos = self.tell()
            line = self._readline().lstrip('\ufeff')
            if line == '':
                # unexpected EOF
                break
            elif line.startswith('#'):
                continue # header
            elif len(line.strip()) == 0:
                continue # empty line delimiter
            else:
                self.seek(pos)
                break

    def _skip_until_article_or_eof(self):
        initial_pos = self.tell()
        while True:
            saved_pos = self.tell()
            line = self._readline()
            if line == '': # eof
                break
            if line[0] in ' \t': # article body
                self.seek(saved_pos)
                break
        return initial_pos != self.tell()

    def _read_article_lines(self, convert=True):
        lines = []
        while True:
            saved_pos = self.tell()
            line = self._readline()
            if line == '': # eof
                break
            elif line[0] in ' \t': # article body
                if convert:
                    line = _clean_tags(line.strip(), None)
                lines.append(line)
            else:
                # we've reached next word title, probably
                self.seek(saved_pos)
                break
        return lines

    def get_next_word(self, convert=True):
        word = self._readline()
        if word == '': # eof
            return None, None

        saved_pos = self.tell()
        skipped_anything = self._skip_until_article_or_eof()
        article = self._read_article_lines(convert)
        if skipped_anything:
            self.seek(saved_pos)

        # Be cautious that words may contain multiple titles, e.g.:
        # En-En_American_Heritage_Dictionary.dsl:
        # 'preeminence', 'preeminently'
        # 'predominately', 'predomination', 'predominator'
        # 'Eurocentrism', 'Eurocentrist'
        #

        article = '\n'.join(self._article_header + article)
        return word.strip(), article


class DSLIndexer(object):
    def __init__(self, filename, dsl_raw_reader):

        self._index = dict()

        if _index_fresh(filename, dsl_raw_reader.filename):
            with open(filename, 'rb') as index_file:
                self._index = pickle.load(index_file)
            return

        size = len(dsl_raw_reader)
        logging.info('Indexing to file %s (dict size %s)', filename, size)
        base_filename = basename(filename)

        dsl_raw_reader.read_header()
        last_percent = 0
        while True:
            pos = dsl_raw_reader.tell()
            current_word, _article = dsl_raw_reader.get_next_word(convert=False)
            if current_word is None: # eof
                break
            self._index[current_word] = pos
            percent = float(pos) / size * 100.
            if percent - last_percent > 10:
                last_percent = percent
                logging.info('Indexing %s... %%%d', base_filename, percent)

        try:
            makedirs(dirname(filename))
        except OSError:
            pass

        with open(filename, 'wb') as index_file:
            pickle.dump(self._index, index_file)
        logging.info('Indexing done (%s entries, %s)',
                     len(self._index), filename)

    def __len__(self):
        return len(self._index)

    def get_pos(self, word):
        return self._index.get(word)


def _index_path(filename):
    return join(expanduser('~/.cache/dsl_index/'), basename(filename) + '.index')


def _index_fresh(index_filename, dsl_filename):
    return exists(index_filename) and getmtime(index_filename) >= getmtime(dsl_filename)


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ('div', 'br'):
            self.parts.append('\n')

    def handle_data(self, data):
        self.parts.append(data)


def _html_text(article, newlines=False):
    parser = _TextExtractor()
    parser.feed(article)
    parser.close()
    if newlines:
        return ''.join(parser.parts)
    return ''.join(p for p in parser.parts if p != '\n')


class DSLLookuper(object):
    def __init__(self, filename, dsl_raw_reader=None, dsl_indexer=None):
        self._filename = filename

        self._dsl_raw_reader = dsl_raw_reader
        if self._dsl_raw_reader is None:
            self._dsl_raw_reader = DSLRawReader(filename)

        self._dsl_indexer = dsl_indexer
        if self._dsl_indexer is None:
            self._dsl_indexer = DSLIndexer(_index_path(filename), self._dsl_raw_reader)

        self._dsl_raw_reader.seek(0)

    def __repr__(self):
        return '%s(%s)' % (self.__class__, self._filename)

    def _find_word(self, word):
        while True:
            pos = self._dsl_raw_reader.tell()
            current_word, article = self._dsl_raw_reader.get_next_word(convert=False)
            if word == current_word:
                self._dsl_raw_reader.seek(pos)
                return self._dsl_raw_reader.get_next_word()[1]
            elif current_word is None:
                logging.info('Could not find word "%s"', word)
                return None

    def lookup(self, word):
        self._dsl_raw_reader.seek(0, 0)
        self._dsl_raw_reader.read_header()
        pos = self._dsl_indexer.get_pos(word)
        if pos is None:
            return None

        self._dsl_raw_reader.seek(pos)
        result = self._find_word(word)
        return result


def check_reference(dsl_lookuper, word, article, depth):
    # Special case for articles in En-En-Longman_DOCE5.dsl
    text = _html_text(article)
    if text.startswith(STR_SEE_MAIN_ENTRY):
        referenced_word = text[len(STR_SEE_MAIN_ENTRY):].strip()
        logging.info('Detected reference from "%s" to "%s" (LongmanDOCE5)', word, referenced_word)
        return lookup_word(dsl_lookuper, referenced_word, depth, with_examples=False)

    # Special case for CambridgeAdvancedLearners
    main_entry_start = article.find(STR_MAIN_ENTRY)
    if main_entry_start != -1:
        article_rest = article[main_entry_start + len(STR_MAIN_ENTRY):]
        match = RE_A_HREF.search(article_rest)
        if match:
            referenced_word = match.group(1)
            if referenced_word != word:
                logging.info('Detected reference from "%s" to "%s" (CambridgeAdvancedLearners)', word, referenced_word)
                more_article, more_examples = lookup_word(dsl_lookuper, referenced_word, depth, with_examples=False)
                return article + more_article, more_examples

    # Special case for LingvoUniversal
    if len(text) < SHORT_ARTICLE_LENGTH:
        match = RE_SHORT_REFERENCE.search(text)
        if match:
            referenced_word = match.group(1)
            if word == referenced_word:
                logging.warning('Self reference from "%s" to "%s", skipping (LingvoUniversal)', word, referenced_word)
            else:
                logging.info('Detected reference from "%s" to "%s" (LingvoUniversal)', word, referenced_word)
                return lookup_word(dsl_lookuper, referenced_word, depth, with_examples=False)

    # Special case for En-En_American_Heritage_Dictionary.dsl
    match = RE_SEE_OTHER.search(text)
    if match:
        referenced_word = match.group(1)
        if referenced_word != word:
            logging.info('Detected reference from "%s" to "%s" (AmericanHeritageDictionary)', word, referenced_word)
            return lookup_word(dsl_lookuper, referenced_word, depth, with_examples=False)

    return article, None


def cleanup_article(article):
    article = article.replace('\t', ' ')
    article = article.replace('\n', '')
    article = RE_REF_DICT.sub('', article)
    return article


def strip_russian_translation(text):
    match = re.search(RUSSIAN_TRANSLATION, text)
    if match is not None:
        text = text[:match.start(0)]
    return text


def strip_dots(text):
    return text.strip('.')


def extract_examples(article):
    result = []
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(article, 'html.parser')
    for tag in ('div', 'span'):
        for element in soup.find_all(tag, class_='sec ex'):
            text = strip_russian_translation(element.text.strip())
            text = strip_dots(text)
            if text:
                result.append(text)
    return result


def lookup_word(dsl_lookuper, word, depth, with_examples=True):
    if depth == 0:
        logging.info('Exceeded recusion limit for word "%s"', word)
        return None, None
    article = dsl_lookuper.lookup(word)
    if article is None:
        return None, None

    # print(dsl_lookuper, file=stderr)
    # print(article, file=stderr)

    article = cleanup_article(article)
    article, _examples = check_reference(dsl_lookuper, word, article, depth-1)

    # print('----------------', file=stderr)
    examples = None
    if with_examples and article is not None:
        examples = extract_examples(article)
    # print('EXAMPLES', examples, file=stderr)

    return article, examples


def _init_index(filename):
    """
    It does not work if this function is a closure. Keep it on
    the module level.
    """
    DSLLookuper(filename)


def _ensure_indexes_present(dsl_filenames):
    """
    This functions is only called for its side effects. It creates DSLLookupers
    for each DSL file in parallel processes to make user DSLIndexers are also
    created in parallel.
    """
    with Pool(processes=None) as pool:
        pool.map(_init_index, dsl_filenames)


def _ensure_missing_indexes(dsl_filenames):
    missing = [f for f in dsl_filenames if not _index_fresh(_index_path(f), f)]
    if len(missing) > 1:
        _ensure_indexes_present(missing)


def _uniq_at(current_chunk, all_words):
    uniq = set(current_chunk) - set(all_words)
    return [word for word in current_chunk if word in uniq]


def lookup(dsls, words):
    _ensure_indexes_present(dsls)
    dsl_lookupers = [DSLLookuper(dsl) for dsl in dsls]
    # print(dsl_reader.lookup('abrade'))
    words_found = 0
    words_missing = 0

    result = []
    for word in words:
        found = 0
        articles = []
        examples = []
        word = word.strip()
        for dsl_reader in dsl_lookupers:
            depth = 5
            article, current_examples = lookup_word(dsl_reader, word, depth)
            if article is not None:
                articles.append(article)
                uniq_examples = _uniq_at(current_examples, examples)
                examples.extend(uniq_examples[:EXAMPLES_PER_DICT])
                found = 1
        if found:
            articles = '<br>'.join(articles)
            articles = articles[:MAX_ARTICLE_LEN]
            examples = ''.join(['<li>%s</li>' % ex for ex in examples])
            if examples:
                examples = '<ul>%s</ul>' % examples
            result.append(articles)
            # print('%s\t%s\t%s' % (word, examples, articles))
            #print(examples, file=stderr)
            words_found += 1
        else:
            words_missing += 1
            # logging.info('Missing word: %s', word)

    # logging.info('Found %d words, %d missing words, %d total',
    #              words_found, words_missing, words_found + words_missing)
    return ''.join(result)


def _expand_dsls(paths, recursive=False):
    result = []
    for path in paths:
        path = expanduser(expandvars(path))
        if isdir(path):
            base = join(path, '**') if recursive else path
            result.extend(sorted(glob(join(base, '*.dsl'), recursive=recursive)
                                 + glob(join(base, '*.dsl.dz'), recursive=recursive)))
        else:
            result.append(path)
    return result


def _article_to_text(article):
    lines = [line.strip() for line in _html_text(article, newlines=True).splitlines()]
    return '\n'.join(line for line in lines if line)


ANSI_COLORS = {
    'black': 30, 'red': 31, 'darkred': 31, 'crimson': 31, 'brown': 33,
    'green': 32, 'darkgreen': 32, 'olive': 33, 'yellow': 33, 'orange': 33,
    'blue': 34, 'navy': 34, 'darkblue': 34, 'steelblue': 36,
    'magenta': 35, 'purple': 35, 'violet': 35,
    'cyan': 36, 'teal': 36, 'gray': 90, 'grey': 90, 'darkgray': 90,
    'white': 37,
}
RE_STYLE_COLOR = re.compile(r'(?:^|;)\s*color\s*:\s*([\w#]+)')
RE_STYLE_INDENT = re.compile(r'margin-left\s*:\s*(\d+)')


class _AnsiRenderer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = []
        self.line = []
        self.indent = 0
        self.stack = []

    def _codes(self, tag, attrs):
        attrs = dict(attrs)
        codes = []
        if tag == 'b':
            codes.append('1')
        elif tag == 'i':
            codes.append('3')
        elif tag == 'u':
            codes.append('4')
        color = attrs.get('color')
        match = RE_STYLE_COLOR.search(attrs.get('style') or '')
        if match:
            color = match.group(1)
        if color and color.lower() in ANSI_COLORS:
            codes.append(str(ANSI_COLORS[color.lower()]))
        return codes

    def _sgr(self):
        codes = [c for _tag, cs in self.stack for c in cs]
        return '\033[0m' + ('\033[%sm' % ';'.join(codes) if codes else '')

    def _flush(self):
        text = ''.join(self.line).strip()
        if text.replace('\033[0m', ''):
            self.lines.append('  ' * self.indent + text + '\033[0m')
        self.line = []

    def handle_starttag(self, tag, attrs):
        if tag in ('div', 'br'):
            self._flush()
            if tag == 'br':
                return
            match = RE_STYLE_INDENT.search(dict(attrs).get('style') or '')
            self.indent = int(match.group(1)) if match else 0
        if tag in ('meta', 'img', 'hr', 'br'):
            return
        self.stack.append((tag, self._codes(tag, attrs)))
        self.line.append(self._sgr())

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break
        self.line.append(self._sgr())
        if tag == 'div':
            self._flush()

    def handle_data(self, data):
        self.line.append(data)


def _article_to_ansi(article):
    renderer = _AnsiRenderer()
    renderer.feed(article)
    renderer.close()
    renderer._flush()
    return '\n'.join(renderer.lines)


def _list_headwords(dsl):
    reader = DSLRawReader(dsl)
    reader.read_header()
    while True:
        word, _article = reader.get_next_word(convert=False)
        if word is None:
            break
        if word:
            yield word


def cli():
    parser = ArgumentParser(
        prog='srst-dsl',
        description='Look up words in DSL dictionaries. Words are taken from '
                    'arguments or, if none given, from stdin (one per line).')
    parser.add_argument('words', nargs='*', help='words to look up')
    parser.add_argument('-d', '--dsl', action='append', default=[],
                        help='DSL file or directory with *.dsl or *.dsl.dz files (repeatable). '
                             'Default: $SRST_DSL (%s-separated)' % pathsep)
    parser.add_argument('-r', '--recursive', action='store_true',
                        help='search directories recursively for dictionaries')
    parser.add_argument('-f', '--format', choices=('text', 'html'), default='text',
                        help='output format (default: text)')
    parser.add_argument('--color', choices=('auto', 'always', 'never'), default='auto',
                        help='colorize text output (default: auto, if stdout is a tty)')
    parser.add_argument('-l', '--list', action='store_true',
                        help='list all headwords of the dictionaries')
    parser.add_argument('-v', '--verbose', action='store_true', help='show logs')
    args = parser.parse_args()

    logging.basicConfig(format=FORMAT,
                        level=logging.INFO if args.verbose else logging.WARNING)

    paths = args.dsl or [p for p in environ.get('SRST_DSL', '').split(pathsep) if p]
    dsls = _expand_dsls(paths, args.recursive)
    if not dsls:
        parser.error('no DSL dictionaries given (use --dsl or $SRST_DSL)')

    try:
        if args.list:
            for dsl in dsls:
                for word in _list_headwords(dsl):
                    print(word)
            return

        words = args.words or [line.strip() for line in sys.stdin]
        words = [word for word in words if word]

        _ensure_missing_indexes(dsls)
        lookupers = [DSLLookuper(dsl) for dsl in dsls]
        color = args.color == 'always' or (args.color == 'auto' and sys.stdout.isatty()
                                           and not environ.get('NO_COLOR'))
        missing = 0
        for word in words:
            found = False
            for lookuper in lookupers:
                article, _examples = lookup_word(lookuper, word, depth=5, with_examples=False)
                if article is None:
                    continue
                found = True
                name = splitext(basename(lookuper._filename))[0]
                if args.format == 'html':
                    print('%s\t%s\t%s' % (word, name, article))
                elif color:
                    print('\033[1;33m== %s [%s] ==\033[0m' % (word, name))
                    print(_article_to_ansi(article))
                    print()
                else:
                    print(_article_to_text(article))
                    print()
            if not found:
                missing += 1
                print('Not found: %s' % word, file=sys.stderr)
    except BrokenPipeError:
        sys.stderr.close()
        return 0
    return 1 if missing and missing == len(words) else 0


def main():
    logging.basicConfig(format=FORMAT, level=logging.DEBUG)
    parser = ArgumentParser('Extract word articles from a DSL file')
    parser.add_argument('--dsl', dest='dsl', type=str, action='append',
                        help='path to a dsl dictionary file')
    args = parser.parse_args()

    #path = '/mnt/big_ntfs/distrib/lang/dictionaries/LDOCE5 for Lingvo/dsl/long-8.dsl'
    #path = '/mnt/big_ntfs/distrib/lang/dictionaries/LDOCE5 for Lingvo/dsl/En-En-Longman_DOCE5.dsl'
    words = [word for word in fileinput.input('-')]
    print(lookup(args.dsl, words))


if __name__ == '__main__':
    main()
