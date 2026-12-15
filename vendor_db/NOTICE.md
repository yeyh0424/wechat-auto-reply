# Third-party notice

`reader.py` is adapted from `wechatauto-replica` version 1.2.7.0,
`wechatauto/db.py`, distributed under the Apache License 2.0.

Source: https://github.com/fanyuantaier/wechatauto-replica
PyPI: https://pypi.org/project/wechatauto-replica/1.2.7.0/
License: see LICENSE.txt in this directory.

Changes: local logger import; removed unused listener and group-member watcher.
The application subclasses this reader to disable key persistence, restrict
reads to contact/session/message databases, pin the selected account, and
support cancellation. No sending, UI activation, process-memory writing,
media download, or network component from the upstream package is included.

Source wheel SHA-256: d29e6e38f183433796b51648c95af0bb2081449eb58332d431a18573d4fa6458
