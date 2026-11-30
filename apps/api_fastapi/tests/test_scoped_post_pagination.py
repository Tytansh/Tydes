"""Profile and Travel pages against both in-memory and executable local SQL."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from test_feed_pagination import feed  # Reuse isolated local/SQL parity fixture.
from app.core.store import store


def profile_page(fixture, author="author", *, cursor=None, limit=25, headers=None):
    params = {"limit": limit}
    if cursor:
        params["cursor"] = cursor
    return fixture.client.get(f"/api/v1/social/profiles/{author}/feed", params=params,
                              headers=fixture.headers if headers is None else headers)


def event_page(fixture, *, cursor=None, limit=25, headers=None, **scope):
    params = {"limit": limit, **scope}
    if cursor:
        params["cursor"] = cursor
    return fixture.client.get("/api/v1/social/events/page", params=params,
                              headers=fixture.headers if headers is None else headers)


def data(response):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def add_event(fixture, index, *, day=None, end=None, post_type="surf_plan", spot_id="spot_balangan",
              user_id="author", visibility="public", created_at=None):
    post = fixture.add(index, user_id=user_id, visibility=visibility, created_at=created_at)
    post = post.model_copy(update={"post_type": post_type, "spot_id": spot_id,
                                  "meetup_date": day or datetime.now(timezone.utc).date(),
                                  "meetup_end_date": end})
    if fixture.sql is not None:
        fixture.sql.execute("UPDATE social_posts SET payload=%s WHERE id=%s",
                            (json.dumps(post.model_dump(mode="json")), post.id))
    else:
        store.posts = [post if item.id == post.id else item for item in store.posts]
    return post


def test_profile_scope_precedes_limit_and_counts_all_visible_posts(feed):
    expected = [feed.add(index, user_id="older-author").id for index in range(140, 197)]
    for index in range(140):
        feed.add(index, user_id="busy-other-author")
    pages, cursor = [], None
    while True:
        page = data(profile_page(feed, "older-author", cursor=cursor))
        assert page["total_count"] == 57
        assert len(page["items"]) <= 25
        pages.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert [entry["post"]["id"] for entry in pages] == expected
    assert all(entry["kind"] == "post" for entry in pages)


def test_profile_reposts_and_exact_count_survive_old_global_cutoff(feed):
    own = [feed.add(index, user_id="viewer") for index in range(60)]
    older = feed.add(200, user_id="other")
    feed.repost(older)
    first = data(profile_page(feed, "viewer"))
    assert first["total_count"] == 61
    assert first["items"][0]["kind"] == "repost"
    assert first["items"][0]["post"]["id"] == older.id
    assert len(first["items"]) == 25 and first["next_cursor"]
    other = data(profile_page(feed, "other"))
    assert other["total_count"] == 1 and other["items"][0]["post"]["id"] == older.id
    assert all(entry["kind"] == "post" for entry in other["items"])


def test_profile_cursor_cannot_be_reused_for_another_author_viewer_or_feed(feed):
    for index in range(35):
        feed.add(index, user_id="author")
    first = data(profile_page(feed))
    cursor = first["next_cursor"]
    assert profile_page(feed, "different", cursor=cursor).status_code == 400
    assert profile_page(feed, cursor=cursor, headers={"Authorization": "Bearer other-token"}).status_code == 400
    assert feed.page(cursor=cursor).status_code == 400
    assert profile_page(feed, cursor="not-a-cursor").status_code == 400


def test_profile_acl_is_applied_to_count_and_every_page(feed):
    for index in range(30):
        feed.add(index, user_id="author", visibility="followers")
    assert data(profile_page(feed))["total_count"] == 0
    feed.follow("author")
    first = data(profile_page(feed))
    assert first["total_count"] == 30 and len(first["items"]) == 25
    feed.block("author", "viewer")
    after_block = data(profile_page(feed, cursor=first["next_cursor"]))
    assert after_block["total_count"] == 0 and after_block["items"] == []


def test_profile_stable_ties_deletion_and_new_posts_dont_shift_cursor(feed):
    for index in range(56):
        feed.add(index, user_id="author", created_at=feed.instant)
    first = data(profile_page(feed))
    feed.delete(first["items"][-1]["post"]["id"])
    feed.add(999, user_id="author", created_at=datetime.now(timezone.utc) + timedelta(seconds=1))
    second = data(profile_page(feed, cursor=first["next_cursor"]))
    third = data(profile_page(feed, cursor=second["next_cursor"]))
    items = first["items"] + second["items"] + third["items"]
    assert [item["post"]["id"] for item in items] == [f"post_{index:03d}" for index in reversed(range(56))]
    assert len({item["entry_id"] for item in items}) == 56
    assert second["total_count"] == 55


def test_travel_includes_ongoing_multiday_and_buddy_events_not_newer_general_posts(feed):
    today = datetime.now(timezone.utc).date()
    ongoing = add_event(feed, 300, day=today - timedelta(days=2), end=today + timedelta(days=1))
    buddy = add_event(feed, 301, post_type="looking_for_buddy", day=today + timedelta(days=1))
    add_event(feed, 302, day=today - timedelta(days=3), end=today - timedelta(days=1))
    add_event(feed, 303, spot_id="spot_bondi")
    for index in range(200):
        feed.add(index)
    spot = store.get_spot("spot_balangan")
    page = data(event_page(feed, country=spot.country, region=spot.region, area=spot.area))
    assert page["total_count"] == 2
    assert [item["id"] for item in page["items"]] == [ongoing.id, buddy.id]


def test_events_paginate_by_date_and_stable_ties_without_truncating_country(feed):
    spot = store.get_spot("spot_balangan")
    today = datetime.now(timezone.utc).date()
    expected = []
    for index in range(57):
        post = add_event(feed, index, day=today + timedelta(days=index // 19), created_at=feed.instant)
        expected.append(post)
    expected.sort(key=lambda post: post.id, reverse=True)
    expected.sort(key=lambda post: post.meetup_date)
    cursor, pages = None, []
    while True:
        page = data(event_page(feed, country=spot.country, cursor=cursor))
        assert page["total_count"] == 57
        pages.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert [item["id"] for item in pages] == [post.id for post in expected]
    assert len({item["id"] for item in pages}) == 57


def test_event_location_and_viewer_are_bound_to_cursor(feed):
    for index in range(30):
        add_event(feed, index)
    spot = store.get_spot("spot_balangan")
    first = data(event_page(feed, country=spot.country))
    cursor = first["next_cursor"]
    assert event_page(feed, country="Australia", cursor=cursor).status_code == 400
    assert event_page(feed, country=spot.country, region=spot.region, cursor=cursor).status_code == 400
    assert event_page(feed, country=spot.country, cursor=cursor,
                      headers={"Authorization": "Bearer other-token"}).status_code == 400
    assert event_page(feed, cursor="bad-cursor").status_code == 400
    assert data(event_page(feed, country="No such country"))["total_count"] == 0


def test_event_acls_apply_before_limit_and_are_rechecked_during_pagination(feed):
    for index in range(30):
        add_event(feed, index, user_id="private", visibility="followers")
    visible = [add_event(feed, index) for index in range(30, 61)]
    first = data(event_page(feed))
    assert first["total_count"] == 31
    assert [item["id"] for item in first["items"]] == [post.id for post in visible[:25]]
    feed.block("author", "viewer")
    assert data(event_page(feed, cursor=first["next_cursor"]))["items"] == []


@pytest.mark.parametrize("endpoint", ["/api/v1/social/profiles/author/feed", "/api/v1/social/events/page"])
def test_scoped_pages_require_verified_identity_and_bound_page_sizes(feed, endpoint):
    assert feed.client.get(endpoint).status_code == 401
    assert feed.client.get(endpoint, headers={"Authorization": "Bearer unverified-token"}).status_code == 403
    assert feed.client.get(endpoint, headers=feed.headers, params={"limit": 51}).status_code == 422
