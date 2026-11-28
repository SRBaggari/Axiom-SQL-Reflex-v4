---
title: Axiom SQL-Reflex
emoji: 🗃️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: Ask questions about Spider databases in plain English
---

# Axiom SQL-Reflex v4

Ask a question in plain English about one of the 166 [Spider](https://yale-lily.github.io/spider)
databases. A local DeepSeek-Coder 6.7B model writes SQL, the app runs it in a
read-only sandbox, checks the result and shows the SQL with its rows. Each
table can also be opened and browsed.

Runs entirely on this Space's CPU, so a question takes roughly 30–60 seconds.
Answers are checked by rules, not verified by hand: treat them as a demo.

- Code: https://github.com/SRBaggari/Axiom-SQL-Reflex-v4
- Original project by Sai Praneeth Reddy Dhadi
- Spider dataset: Yu et al., 2018, CC BY-SA 4.0
- Model: deepseek-ai/deepseek-coder-6.7b-instruct (GGUF by TheBloke)
