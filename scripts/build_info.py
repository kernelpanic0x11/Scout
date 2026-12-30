"""Embed the source identity for Scout's serial release receipt."""
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

Import('env')
root = Path(env.subst('$PROJECT_DIR'))
build = Path(env.subst('$BUILD_DIR'))
build.mkdir(parents=True, exist_ok=True)
paths = [root / name for name in ('platformio.ini', 'partitions.csv', 'scripts/build_info.py')]
paths += sorted((root / 'src').rglob('*.cpp'))
paths += sorted((root / 'src').rglob('*.h'))
paths += sorted((root / 'lib').rglob('*.h'))
hash_ = sha256()
for path in paths:
    hash_.update(str(path.relative_to(root)).encode() + b'\0' + path.read_bytes())
source = hash_.hexdigest()[:16]
built = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
(build / 'ScoutBuildInfo.h').write_text(
    f'#define SCOUT_SOURCE "{source}"\n#define SCOUT_BUILT_AT "{built}"\n')
env.Append(CPPPATH=[str(build)])
