# Niro Desk report viewer

The standalone PyQt6 viewer accepts a UTF-8 JSON object on standard input with
`language`, `title`, `columns` and `rows` fields. Headings and cells are
strings. Language can be `fa` or `en`. The application supplies the
authorized columns and filtered rows when starting the viewer.

Use `python preview.py --self-test` to check the installed PyQt6 runtime and
table search. The viewer source is distributed under GPL version 3 as described
in the [license](LICENSE). Corresponding PyQt6 sources are available from
the distribution's pinned [PyQt6 release](https://pypi.org/project/PyQt6/6.10.2/#files).
