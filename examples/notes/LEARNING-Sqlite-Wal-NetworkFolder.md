---
topic: SQLite database in a synced folder
tags: [sqlite, sync]
domain: data
kind: gotcha
status: hypothesis
captured: 2026-01-15
machine: desktop
---

# Do not keep a live SQLite file in a synced folder

The sync client can copy the database while it is being written, and create conflict copies.
Keep it in a local data folder and rebuild it on each machine.
