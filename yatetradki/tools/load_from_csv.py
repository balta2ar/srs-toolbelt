#!/usr/bin/env python2

# See
# https://www.juliensobczak.com/tell/2016/12/26/anki-scripting.html
#


import argparse
import csv
import io
import re
from os import getcwd
from os import getenv
from os.path import join
from shutil import which
from subprocess import run
import sys

#sys.path.insert(0, '/usr/share/anki')

from anki.collection import Collection
from yatetradki.tools.anki_backend import sync_open_collection
from yatetradki.tools.log import get_logger
from yatetradki.tools.pronunciation import Pronunciation
from yatetradki.utils import cleanup_query
from yatetradki.utils import html_to_text
from yatetradki.utils import mute_networking_logging

_logger = get_logger('load_from_csv')

NOTIFY_HEAD = 3
NOTIFY_TAIL = 3
NOTIFY_LINE_LIMIT = 100


#COLLECTION = '/home/bz/Documents/Anki/bz/collection.anki2'
COLLECTION = '/home/bz/.local/share/Anki2/bz/collection.anki2'

def web_sync(col):
    sync_open_collection(col)

def escape(s): return re.sub(r'([\\"*_])', r'\\\1', s)

def shorten(s, limit=NOTIFY_LINE_LIMIT):
    s = html_to_text(s).strip()
    return s if len(s) <= limit else s[:limit] + '...'

def format_added(deck, added):
    lines = [shorten(w) for w in added]
    if len(lines) > NOTIFY_HEAD + NOTIFY_TAIL:
        lines = lines[:NOTIFY_HEAD] + ['...'] + lines[-NOTIFY_TAIL:]
    return 'Deck: {0}\nAdded words ({1}):\n{2}'.format(
        deck, len(added), '\n'.join(lines))

def notify(message):
    if which('telegram-notify') is None:
        _logger.warning('telegram-notify is not installed, skipping notification')
        return
    mute_networking_logging()
    run(['telegram-notify', message])

def read_rows(path, fields):
    """Return (rows, tags column index or None); a header row must start with fields."""
    with io.open(path, encoding='utf8', newline='') as f:
        rows = [row for row in csv.reader(f, delimiter='\t') if row]
    if rows and rows[0][:len(fields)] == fields:
        header, rows = rows[0], rows[1:]
        return rows, header.index('Tags') if 'Tags' in header else None
    return rows, None

def load_from_csv(args):
    col = Collection(args.collection)
    pronunciation = Pronunciation(args.audio)

    # Set the model
    modelBasic = col.models.by_name(args.model)
    deck = col.decks.by_name(args.deck)
    col.decks.select(deck['id'])
    col.decks.current()['mid'] = modelBasic['id']

    rows, tags_index = read_rows(join(getcwd(), args.csv), args.fields)
    query_template = 'deck:"%s" note:"%s" word:"%s"'
    added = []
    for row in rows:
        fields = dict(zip(args.fields, row))
        word = fields['Word']
        tags = row[tags_index].split() if tags_index is not None and tags_index < len(row) else []
        query = query_template % (args.deck, args.model, escape(word))
        _logger.debug('>>> QUERY: %s', query)

        found_notes = col.find_notes(query)
        if len(found_notes) > 1:
            _logger.warning('Ambiguous word, %s notes match, skipping: %s', len(found_notes), word)
            continue
        if found_notes:
            if not args.update:
                _logger.debug('Skipping word %s', word)
                continue
            _logger.debug('Updating note %s', found_notes[0])
            note = col.get_note(found_notes[0])
        else:
            _logger.info('Notes not found for word %s, creating new one', word)
            note = col.newNote()
        note.note_type()['did'] = deck['id']
        _logger.debug('Fields to set: %s', fields)

        if args.audio and args.audio != 'none':
            pronunciation.fill(word, col, fields)

        missing_tags = [tag for tag in tags if not note.has_tag(tag)]
        current = [note.fields[args.fields.index(field)] for field in fields]
        if current == list(fields.values()) and not missing_tags: continue

        for field, value in fields.items():
            note.fields[args.fields.index(field)] = value
        for tag in missing_tags:
            note.add_tag(tag)

        if found_notes:
            _logger.info('Updated: %s', word)
        else:
            col.addNote(note)
            added.append(word)
            _logger.info('Added: %s', word)

        # note.flush()
        col.update_note(note)

    if args.sync:
        web_sync(col)

    if added:
        notify(format_added(args.deck, added))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", help="File to import data from (it actually splits by TAB, to it's a TSV file)", required=False)
    parser.add_argument("--deck", help="Deck name to import to", required=True)
    parser.add_argument("--model", help="Model to use (card type)", required=True)
    parser.add_argument("--fields", help="List of fields of the model, e.g. Word,Example,Description,Summary", required=True)
    parser.add_argument("--update", help="True if existing notes should be updated",
        default=False, action='store_true')
    parser.add_argument("--audio", choices=['none', 'norwegian', 'korean', 'english'],
        help="If set, add audio generated by TTS depending on the choice",
        default='none')
    parser.add_argument("--collection", default=COLLECTION, help="Anki collection file (default: %(default)s)")
    parser.add_argument("--sync", help="Run web sync after adding audio in case there were changes",
        default=False, action='store_true')
    args = parser.parse_args()
    args.fields = args.fields.split(',')
    _logger.info('Args: %s', args)

    load_from_csv(args)


if __name__ == '__main__':
    main()
