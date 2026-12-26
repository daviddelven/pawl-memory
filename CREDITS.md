# Credits

This project adapts ideas from other people. None of them endorses it or maintains it.

- **Daniel Miessler**, Personal AI Infrastructure (PAI), now [LifeOS](https://github.com/danielmiessler/LifeOS) (MIT). See his [article](https://danielmiessler.com/blog/personal-ai-infrastructure) and [video](https://www.youtube.com/watch?v=iKwRWwabkEc). The separation between raw transcripts, `WORK/` and `LEARNING/`, and memory as plain files fed by hooks. This is not a fork and not a port: it is a smaller design for one person on several machines.
- **Jens-Christian Fischer** ([jcfischer](https://github.com/jcfischer)). I discovered PAI through him, and his [projects around it](https://github.com/jcfischer?tab=repositories&q=PAI) were an inspiration for this simplified version.
- **Nick Saraev**, video [The NEW Way to Build a Second Brain w/ Claude](https://www.youtube.com/watch?v=LP7bfT4vOlo), first published as "Build Your Personal Knowledge Base With AI (Step by Step)". `scripts/kb.py` is adapted from the prompt shared with it: one SQLite file, FTS5 with bm25, rank fusion, recency and superseded records. The header of the script lists what changed.
- **Andrej Karpathy**, [llm-wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). The idea of compiling many raw notes into one current page per subject, here `entities/`.
