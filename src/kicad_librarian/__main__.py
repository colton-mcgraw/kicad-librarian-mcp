"""``python -m kicad_librarian``: same as the kicad-librarian-mcp command
(add ``--reload`` when developing, see supervisor.py).

Claude Desktop should launch the server this way (command = the venv's python,
args = ["-m", "kicad_librarian"]). On Windows a running kicad-librarian-mcp.exe is
locked, so ``pip install -e .`` can't rewrite it while Claude Desktop is open;
python.exe is never rewritten by pip, so updates install cleanly.
"""

from .server import main

main()
