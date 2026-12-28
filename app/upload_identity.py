"""One attachment per deliberate selection. Identical bytes can be selected twice."""
from uuid import UUID, NAMESPACE_URL, uuid5


def attachment_id(upload_id):
    """Derive a stable database primary key, distinct from random legacy IDs.

    The client token is a name, never an authorization credential or byte hash.
    """
    if not isinstance(upload_id, str) or len(upload_id) != 36:
        raise ValueError('Invalid upload ID')
    token = UUID(upload_id)
    if token.version != 4 or str(token) != upload_id:
        raise ValueError('Invalid upload ID')
    return str(uuid5(NAMESPACE_URL, 'urn:portable:dfl:intake:v1:' + upload_id))
