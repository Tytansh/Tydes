"""Member-only community media using fake providers; no live uploads."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import importlib

import pytest
from fastapi import HTTPException

from app.core import chat_media
from test_chat_media import fixture
from test_community import room, join, request

_authorize = chat_media.authorize_context
_exists = chat_media._message_exists


@pytest.fixture
def media(room, fixture, monkeypatch):
    _, ledger, photo, video = fixture
    monkeypatch.setattr(importlib.import_module('app.core.media_uploads'), 'upload_ledger', ledger)
    monkeypatch.setattr(importlib.import_module('app.core.community'), 'get_community_service', lambda: room.service)
    monkeypatch.setattr(chat_media, 'authorize_context', _authorize)
    monkeypatch.setattr(chat_media, '_message_exists', _exists)
    return room, ledger


def ready(media, kind='photo', scope='uluwatu'):
    room, ledger = media
    user = room.users['host']
    identifier = chat_media.reserve(user, 'community', scope, kind,
        'image/jpeg' if kind == 'photo' else 'video/mp4', 16, '127.0.0.1')['id']
    assert chat_media.complete(user, identifier)['status'] == 'ready'
    return identifier


def post(room, identifier, key='media_1', text=''):
    return request(room, 'POST', '/messages', json={
        'text': text, 'attachment_id': identifier, 'client_message_id': key})


@pytest.mark.parametrize('kind', ['photo', 'video'])
def test_attachment_only_send_caption_retry_scope_and_cleanup(media, kind):
    room, ledger = media
    join(room); join(room, 'guest')
    identifier = ready(media, kind)
    sent = post(room, identifier)
    assert sent.status_code == 200, sent.text
    row = sent.json()['message']
    assert row['attachment'] == {'id': identifier, 'media_type': kind}
    assert 'signature' not in sent.text and 'private-r2' not in sent.text
    assert post(room, identifier).json()['message']['id'] == row['id']
    assert post(room, identifier, text='Changed caption').status_code == 409
    assert post(room, identifier, key='reuse').status_code == 409
    owner, guest = room.users['host'], room.users['guest']
    assert ledger.get(identifier, owner.id).status == 'used'
    assert chat_media.access(guest, identifier, 'community', 'uluwatu')['id'] == identifier
    assert request(room, 'GET', '/messages', 'guest').json()['messages'][0]['attachment']['id'] == identifier
    assert request(room, 'DELETE', '/messages/'+row['id']).status_code == 200
    assert ledger.get(identifier, owner.id).status == 'deletion_pending'
    with pytest.raises(HTTPException):
        chat_media.access(guest, identifier, 'community', 'uluwatu')


@pytest.mark.parametrize('restriction', ['left', 'unjoined', 'blocked', 'sender_blocked', 'banned', 'expired', 'removed', 'wrong_scope'])
def test_every_access_rechecks_membership_sender_and_message(media, restriction):
    room, ledger = media
    join(room); join(room, 'guest')
    identifier = ready(media)
    row = post(room, identifier).json()['message']
    guest = room.users['guest']
    assert chat_media.access(guest, identifier, 'community', 'uluwatu')['id'] == identifier
    scope = 'uluwatu'
    if restriction == 'left':
        request(room, 'POST', '/leave', 'guest')
    elif restriction == 'unjoined':
        guest = room.users['other']
    elif restriction == 'blocked':
        room.blocks[guest.id].add(room.users['host'].id)
    elif restriction == 'sender_blocked':
        room.blocks[room.users['host'].id].add(guest.id)
    elif restriction == 'banned':
        room.users['host'] = room.users['host'].model_copy(update={'banned': True})
    elif restriction == 'expired':
        with room.repo.state(write=True) as data:
            data['rooms']['uluwatu']['messages'][0]['created_at'] = (datetime.now(timezone.utc)-timedelta(days=31)).isoformat()
    elif restriction == 'removed':
        room.repo.hide('uluwatu', 'admin', row['id'], admin=True)
    else:
        scope = 'siargao'
    with pytest.raises(HTTPException):
        chat_media.access(guest, identifier, 'community', scope)


def test_reservation_completion_and_commit_require_current_membership(media):
    room, ledger = media
    user = room.users['host']
    with pytest.raises(HTTPException):
        ready(media)
    join(room)
    identifier = chat_media.reserve(user, 'community', 'uluwatu', 'photo', 'image/jpeg', 16, '127.0.0.1')['id']
    request(room, 'POST', '/leave')
    with pytest.raises(HTTPException):
        chat_media.complete(user, identifier)
    assert post(room, identifier).status_code == 403
    join(room)
    chat_media.complete(user, identifier)
    # Existing private storage is never transferable between rooms, users or DM/event contexts.
    for change in ({'scope_type': 'event'}, {'scope_id': 'siargao'}, {'user_id': room.users['guest'].id}):
        original = ledger.memory._memory[identifier]
        ledger.memory._memory[identifier] = replace(original, **change)
        assert post(room, identifier).status_code == 409
        ledger.memory._memory[identifier] = original
    assert post(room, identifier, text='See you at sunset').status_code == 200


def test_attachment_pruning_queues_only_removed_room_messages(media):
    room, ledger = media
    join(room)
    identifier = ready(media)
    post(room, identifier)
    with room.repo.state(write=True) as data:
        data['rooms']['uluwatu']['messages'][0]['created_at'] = (datetime.now(timezone.utc)-timedelta(days=31)).isoformat()
    room.repo.send('uluwatu', room.users['host'], 'New plan', 'new')
    assert ledger.get(identifier, room.users['host'].id).status == 'deletion_pending'
