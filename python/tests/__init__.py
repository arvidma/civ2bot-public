"""The unit tests. The library's log goes to a list here, not to stderr: a test that wants it uses logs.captured()."""
from civ2bot import logs

logs.configure(logs.Memory())
