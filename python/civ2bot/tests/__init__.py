"""The unit tests. The library's log goes to a list here, not to stderr: a test that wants it uses logs.captured().

Every temporary file or directory a test makes lands under one directory that goes when the run ends: several tests
(and the tools they drive) leave theirs behind, about 12 MB a run, and /tmp is a small tmpfs."""
import atexit
import shutil
import tempfile

from civ2bot import logs

tempfile.tempdir = tempfile.mkdtemp(prefix="civ2bot-tests-")
atexit.register(shutil.rmtree, tempfile.tempdir, True)

logs.configure(logs.Memory())
