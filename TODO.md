# TODO

- `get_email` does not list a message's attachments, so a session cannot tell that there are any.
- `find_email_contact`: Google documents a warm-up search with an empty query before the first `searchContacts`; without
  it a first search may answer from an old copy. Not seen here; try it with a contact added that day.
- No CI: tests run only by hand (status-hub docs/CI.md has the pattern).

- Started by an interpreter without `ops_report`, the server says so only on stderr, so its failures reach nobody.
