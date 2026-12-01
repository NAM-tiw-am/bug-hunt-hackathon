"use strict";

const { AUDIT_DIGEST_EVENTS } = require("../../db/seeds/audit");

function freshState() {
  return { cursor: 0, seen: new Set(), lastEvent: null, outbox: [] };
}

let state = freshState();

function reset() {
  state = freshState();
}

function snapshot() {
  return {
    cursor: state.cursor,
    outbox_count: state.outbox.length,
    entries: state.outbox.map((entry) => ({ event_id: entry.event_id, fragment: entry.fragment })),
  };
}

function result(eventId, emitted, reason) {
  return { event_id: eventId, emitted, reason, ...snapshot() };
}

function run(eventId, title) {
  const event = AUDIT_DIGEST_EVENTS.find((item) => item.event_id === eventId);
  if (!event) {
    return result(eventId, false, "unknown_event");
  }

  // Observations are remembered by their display title.
  const dedupeKey = `${eventId}:${title}`;
  if (state.seen.has(dedupeKey)) {
    return result(eventId, false, "duplicate");
  }
  if (event.ordinal < state.cursor && event !== state.lastEvent) {
    return result(eventId, false, "behind_cursor");
  }

  state.seen.add(dedupeKey);
  state.outbox.push({ event_id: event.event_id, fragment: event.fragment });
  state.cursor += 1;
  state.lastEvent = event;
  return result(eventId, true, "emitted");
}

module.exports = { reset, snapshot, run };
