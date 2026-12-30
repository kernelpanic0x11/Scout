"""Which surveillance vendor a radio sighting belongs to.

Flock Safety is the vendor this rig has the most evidence for, but it is not the
only license plate reader and body camera that broadcasts. The deck already
hears both radios, so one table answers "whose camera is this" for a sighting
that arrived with the scan already in hand. Nothing here transmits, associates
or stores a frame.

Two levels, which is the promise ``flock_watch`` already makes:

* ``high``   the vendor's own announcement: the SSID its firmware broadcasts or
             its own IEEE registration. Spoken once and shown on the panel.
* ``medium`` a field capture or a shared pattern. Written to the log only, so a
             guess about someone's camera never talks over the room.

An address is the weakest of the four kinds, because most of the prefixes seen
at a camera are registered to the silicon vendor. Twenty-one of the thirty
field-observed Flock prefixes belong to Liteon, and only ``b4:1e:52`` is Flock's
own registration, so an address hit names a device near the camera and not the
camera itself.

The fifth kind is the Bluetooth manufacturer id, which is where the external
battery pack announces itself. ``0x09c8`` is filed under Xuntong, the pack
maker, not Flock, so it names the battery a camera carries rather than the
camera.

Adding a vendor is one tuple. Keep the reason strings short and stable, they
appear in the drive log and the tests match them.
"""

import re

# (pattern, vendor, reason, confidence) matched against an access point SSID.
SSID = (
    # The provisioning name is "Flock-" and six hex digits. The word alone still
    # names the vendor, but two ordinary networks that mention it do not, so
    # they are read first and stay at medium.
    (r'^flock[-\s]+(guest|freight)\b', 'Flock', 'flock mention', 'medium'),
    (r'^flock-[0-9a-f]{6}$', 'Flock', 'flock ssid', 'high'),
    (r'^flock', 'Flock', 'flock ssid', 'high'),
    (r'flck', 'Flock', 'test_flck ssid', 'high'),
    (r'fs ext battery', 'Flock', 'battery pack ssid', 'high'),
    (r'^flockcam', 'Flock', 'flockcam ssid', 'high'),
    (r'^pigvision', 'Flock', 'pigvision ssid', 'high'),
    (r'^fs-[0-9a-f]{4,}$', 'Flock', 'flock ssid', 'high'),
    (r'watchguard', 'WatchGuard', 'watchguard ssid', 'medium'),
    (r'autovu', 'Genetec', 'autovu ssid', 'medium'),
    (r'genetec', 'Genetec', 'genetec ssid', 'medium'),
    (r'utility', 'Utility', 'utility ssid', 'medium'),
    (r'axon', 'Axon', 'axon ssid', 'medium'),
)

# (pattern, vendor, reason, confidence) matched against a Bluetooth name.
BLE = (
    (r'^penguin-\d+', 'Flock', 'penguin', 'high'),
    (r'^penguin', 'Flock', 'penguin', 'high'),
    (r'^fs ext battery', 'Flock', 'battery pack', 'high'),
    (r'^fs-[0-9a-f]{4,}$', 'Flock', 'flock bluetooth', 'high'),
    (r'^flock', 'Flock', 'flock bluetooth', 'high'),
    (r'^flockcam', 'Flock', 'flockcam bluetooth', 'high'),
    (r'^pigvision', 'Flock', 'pigvision bluetooth', 'high'),
    (r'^rwls-', 'Flock', 'rwls bluetooth', 'high'),
    (r'^axon', 'Axon', 'axon bluetooth', 'medium'),
)

# (company id, vendor, reason, confidence) matched against the Bluetooth
# manufacturer-specific data, which is read instead of the name because a pack
# advertising without a name still carries its maker.
COMPANY = (
    (0x09c8, 'Flock', 'battery ble company', 'high'),
)

# (prefix, vendor, reason, confidence) matched against the first three octets.
OUI = (
    # Flock Safety's own IEEE registration, so this prefix alone is a camera.
    ('b4:1e:52', 'Flock', 'flock oui', 'high'),
    # Radios captured at or near a camera. A prefix is a nearby device, not
    # proof that the device is the camera, so these stay medium.
    ('24:b2:b9', 'Flock', 'radio oui', 'medium'),
    ('f4:6a:dd', 'Flock', 'radio oui', 'medium'),
    ('d8:f3:bc', 'Flock', 'radio oui', 'medium'),
    ('c0:35:32', 'Flock', 'radio oui', 'medium'),
    ('70:c9:4e', 'Flock', 'radio oui', 'medium'),
    ('3c:91:80', 'Flock', 'radio oui', 'medium'),
    ('08:3a:88', 'Flock', 'radio oui', 'medium'),
    ('14:5a:fc', 'Flock', 'radio oui', 'medium'),
    ('80:30:49', 'Flock', 'radio oui', 'medium'),
    ('9c:2f:9d', 'Flock', 'radio oui', 'medium'),
    ('e0:0a:f6', 'Flock', 'radio oui', 'medium'),
    ('e4:aa:ea', 'Flock', 'radio oui', 'medium'),
    ('00:f4:8d', 'Flock', 'radio oui', 'medium'),
    ('b8:35:32', 'Flock', 'radio oui', 'medium'),
    ('94:08:53', 'Flock', 'radio oui', 'medium'),
    ('74:4c:a1', 'Flock', 'radio oui', 'medium'),
    ('f8:a2:d6', 'Flock', 'radio oui', 'medium'),
    ('e8:d0:fc', 'Flock', 'radio oui', 'medium'),
    ('e0:4f:43', 'Flock', 'radio oui', 'medium'),
    ('b8:1e:a4', 'Flock', 'radio oui', 'medium'),
    ('70:08:94', 'Flock', 'radio oui', 'medium'),
    ('3c:71:bf', 'Flock', 'radio oui', 'medium'),
    ('64:6e:69', 'Flock', 'radio oui', 'medium'),
    ('48:27:ea', 'Flock', 'radio oui', 'medium'),
    ('a4:cf:12', 'Flock', 'radio oui', 'medium'),
    ('58:8e:81', 'Flock', 'battery oui', 'medium'),
    ('ec:1b:bd', 'Flock', 'battery oui', 'medium'),
    ('90:35:ea', 'Flock', 'battery oui', 'medium'),
    ('94:34:69', 'Flock', 'battery oui', 'medium'),
    ('f0:82:c0', 'Flock', 'battery oui', 'medium'),
    # Observed at fielded cameras by the community tables and kept without a
    # field capture of our own, so they stay at the same weaker level.
    ('d0:39:57', 'Flock', 'radio oui', 'medium'),
    ('58:00:e3', 'Flock', 'radio oui', 'medium'),
    ('5c:93:a2', 'Flock', 'radio oui', 'medium'),
    ('38:5b:44', 'Flock', 'radio oui', 'medium'),
    ('14:b5:cd', 'Flock', 'radio oui', 'medium'),
)

# A vendor phrase stays fixed, so a hit never carries an identifier of whoever
# was walking past. An unknown vendor still speaks, it just does not name one.
PHRASES = {'Flock': 'Flock camera detected.'}
FALLBACK = 'Camera detected.'

_SSID = tuple((re.compile(pattern, re.I), vendor, reason, confidence)
              for pattern, vendor, reason, confidence in SSID)
_BLE = tuple((re.compile(pattern, re.I), vendor, reason, confidence)
             for pattern, vendor, reason, confidence in BLE)


def _match(table, text):
    for pattern, vendor, reason, confidence in table:
        if text and pattern.search(text):
            return confidence, vendor, reason
    return None


def _oui(mac):
    digits = re.sub(r'[^0-9a-f]', '', str(mac).lower())
    if len(digits) < 6:
        return None
    return ':'.join(digits[index:index + 2] for index in range(0, 6, 2))


def classify(ssid='', name='', mac='', company=None):
    """Return (confidence, vendor, reason) for the strongest signature, or Nones.

    High evidence is checked across every kind before any medium evidence, so a
    vendor's own SSID is never downgraded by an unrelated address prefix.
    ``company`` is the Bluetooth manufacturer id, which is the only field that
    survives an advertisement with no name.
    """
    found = [_match(_SSID, ssid), _match(_BLE, name)]
    if company is not None:
        try:
            company = int(company, 0) if isinstance(company, str) else int(company)
        except (TypeError, ValueError):
            company = None
        if company is not None:
            for entry, vendor, reason, confidence in COMPANY:
                if company == entry:
                    found.append((confidence, vendor, reason))
                    break
    if mac:
        prefix = _oui(mac)
        for entry, vendor, reason, confidence in OUI:
            if prefix == entry:
                found.append((confidence, vendor, reason))
                break
    for confidence in ('high', 'medium'):
        for item in found:
            if item and item[0] == confidence:
                return item
    return None, None, None


def phrase(vendor):
    """The fixed sentence for a vendor, carrying no captured identifier."""
    if not vendor:
        return FALLBACK
    return PHRASES.get(vendor, vendor + ' camera detected.')


def vendors():
    """Every vendor this table knows about, for a status line or a test."""
    names = {vendor for _, vendor, _, _ in SSID}
    names |= {vendor for _, vendor, _, _ in BLE}
    names |= {vendor for _, vendor, _, _ in COMPANY}
    names |= {vendor for _, vendor, _, _ in OUI}
    return tuple(sorted(names))
