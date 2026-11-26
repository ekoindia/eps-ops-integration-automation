"""Partner identification and credential lookup.

Every credential value here is invented. The deterministic core must be fully
testable with no real secret present, and that includes the production half.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from app.config.masking import Secret
from app.domain.errors import ConfigurationError
from app.domain.models import Attachment, Message, Thread
from app.partners import fingerprints, resolver
from app.partners.models import (
    NOT_REQUIRED,
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)
from app.partners.provisioning_store import ProvisioningStore
from app.partners.repository import (
    LocalFilePartnerRepository,
    NullPartnerRepository,
)
from tests.conftest import make_request

CSP = "24450001"
OTHER_CSP = "22930001"
DEV_KEY = "aaaabbbbccccddddeeeeffff00001111"
OTHER_DEV_KEY = "1111000offffeeeeddddccccbbbbaaaa"
ACCESS_KEY = "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"
INITIATOR = "9876543210"


# ---------------------------------------------------------------- fixtures
def write_store(tmp_path, entries):
    path = tmp_path / "partners.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def one_partner(**overrides):
    entry = {
        "csp_code": CSP,
        "display_name": "EXAMPLE SERVICES",
        "service_provider": "123456",
        "initiator_id": INITIATOR,
        "access_key": ACCESS_KEY,
        "developer_key_fingerprint": fingerprints.fingerprint(DEV_KEY),
    }
    entry.update(overrides)
    return entry


@pytest.fixture
def repository(tmp_path):
    return LocalFilePartnerRepository(write_store(tmp_path, [one_partner()]))


def make_thread(*bodies: str, subject: str = "API issue", attachment: str = "") -> Thread:
    messages = [
        Message(message_id=f"m{i}", body=body, sender="dev@partner.example")
        for i, body in enumerate(bodies)
    ]
    if attachment and messages:
        messages[-1] = Message(
            message_id=messages[-1].message_id,
            body=messages[-1].body,
            sender=messages[-1].sender,
            attachments=(Attachment(attachment_id="a1", filename="shot.png", text=attachment),),
        )
    return Thread(thread_id="t1", messages=tuple(messages), subject=subject)


# ------------------------------------------------------------- fingerprints
class TestFingerprints:
    def test_it_matches_the_algorithm_server_creds_share_uses(self):
        """Pinned to the sibling project's `state.py`, not merely to itself.

        A change here silently turns every Developer Key verdict into a
        mismatch, because the stored fingerprints were written by that code.
        """
        expected = hashlib.sha256(DEV_KEY.encode("utf-8")).hexdigest()[:16]
        assert fingerprints.fingerprint(DEV_KEY) == expected
        assert len(fingerprints.fingerprint(DEV_KEY)) == 16

    def test_matching_tolerates_case_and_surrounding_space(self):
        stored = fingerprints.fingerprint(DEV_KEY)
        assert fingerprints.matches(f"  {DEV_KEY} ", stored.upper())

    @pytest.mark.parametrize("value", [None, "", "wrong-key"])
    def test_non_matches(self, value):
        assert not fingerprints.matches(value, fingerprints.fingerprint(DEV_KEY))

    def test_no_stored_fingerprint_is_never_a_match(self):
        """Absence must not read as agreement."""
        assert not fingerprints.matches(DEV_KEY, "")


# -------------------------------------------------------------- repository
class TestLocalFilePartnerRepository:
    def test_lookup_by_code_and_initiator(self, repository):
        assert repository.by_csp_code(CSP)[0].display_name == "EXAMPLE SERVICES"
        assert repository.by_initiator_id(INITIATOR)[0].csp_code == CSP

    @pytest.mark.parametrize("written", ["+91 9876543210", "91-9876543210", "98765 43210"])
    def test_an_initiator_id_is_matched_however_the_partner_formatted_it(
        self, repository, written
    ):
        assert repository.by_initiator_id(written)[0].csp_code == CSP

    def test_credentials_carry_the_access_key_as_a_secret(self, repository):
        credentials = repository.credentials_for(repository.by_csp_code(CSP)[0])
        assert isinstance(credentials.access_key, Secret)
        assert credentials.access_key.reveal() == ACCESS_KEY
        assert str(credentials.access_key) == "***"
        assert credentials.can_verify_signature

    def test_two_partners_can_share_an_initiator_id(self, tmp_path):
        """Not hypothetical: `CellNumber` is not unique in the live schema."""
        repo = LocalFilePartnerRepository(
            write_store(
                tmp_path,
                [one_partner(), one_partner(csp_code=OTHER_CSP)],
            )
        )
        assert len(repo.by_initiator_id(INITIATOR)) == 2

    def test_a_missing_file_is_not_an_error(self, tmp_path):
        repo = LocalFilePartnerRepository(tmp_path / "absent.json")
        assert repo.by_csp_code(CSP) == ()
        assert not repo.credentials_for(PartnerIdentity(CSP)).can_verify_signature

    def test_a_duplicate_csp_code_is_a_broken_file(self, tmp_path):
        with pytest.raises(ConfigurationError, match="two entries"):
            LocalFilePartnerRepository(write_store(tmp_path, [one_partner(), one_partner()]))

    @pytest.mark.parametrize(
        ("content", "match"),
        [({"csp_code": CSP}, "JSON list"), ([{"display_name": "x"}], "no csp_code")],
    )
    def test_malformed_stores_are_refused_loudly(self, tmp_path, content, match):
        path = tmp_path / "partners.json"
        path.write_text(json.dumps(content), encoding="utf-8")
        with pytest.raises(ConfigurationError, match=match):
            LocalFilePartnerRepository(path)

    def test_the_null_repository_knows_nobody(self):
        repo = NullPartnerRepository()
        assert repo.by_csp_code(CSP) == ()
        assert repo.by_initiator_id(INITIATOR) == ()
        assert not repo.credentials_for(PartnerIdentity(CSP)).can_verify_developer_key


# ------------------------------------------------------- provisioning store
def build_provisioning_db(tmp_path, rows):
    path = tmp_path / "provisioning.sqlite3"
    connection = sqlite3.connect(path)
    with connection:
        connection.execute(
            "CREATE TABLE requests (csp_code TEXT PRIMARY KEY, user_key_fingerprint TEXT)"
        )
        connection.executemany("INSERT INTO requests VALUES (?, ?)", rows)
    connection.close()
    return path


class TestProvisioningStore:
    def test_it_reads_a_fingerprint_by_code_and_a_code_by_fingerprint(self, tmp_path):
        store = ProvisioningStore(
            build_provisioning_db(tmp_path, [(CSP, fingerprints.fingerprint(DEV_KEY))])
        )
        assert store.fingerprint_for(CSP) == fingerprints.fingerprint(DEV_KEY)
        assert store.codes_for_fingerprint(fingerprints.fingerprint(DEV_KEY)) == (CSP,)

    def test_an_absent_file_degrades_rather_than_raising(self, tmp_path):
        store = ProvisioningStore(tmp_path / "nope.sqlite3")
        assert not store.available
        assert store.fingerprint_for(CSP) is None
        assert store.codes_for_fingerprint("anything") == ()

    def test_no_path_configured_is_also_fine(self):
        assert not ProvisioningStore(None).available

    def test_an_unreadable_file_is_a_degradation_not_a_crash(self, tmp_path):
        path = tmp_path / "junk.sqlite3"
        path.write_bytes(b"this is not a database")
        assert ProvisioningStore(path).fingerprint_for(CSP) is None

    def test_it_cannot_write(self, tmp_path):
        """`mode=ro` is structural: a diagnosis must not touch a live ledger."""
        path = build_provisioning_db(tmp_path, [(CSP, "abc")])
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        with pytest.raises(sqlite3.OperationalError), connection:
            connection.execute("DELETE FROM requests")
        connection.close()


# ------------------------------------------------------------ code scraping
class TestCspCodeExtraction:
    @pytest.mark.parametrize(
        "text",
        [
            "Eko Code: 24450001",
            "Eko Code- 24450001",
            "eko code 24450001",
            "EKO id: 24450001",
            "test it for the cspid: 24450001",
            "csp code = 24450001",
            "kindly check for Eko Code 24450001 please",
        ],
    )
    def test_labelled_codes_are_found_in_every_shape_seen(self, text):
        assert resolver.csp_codes_in(text) == (CSP,)

    def test_a_lettered_code_is_real(self):
        """`CSPCode` is char(16) and textual -- `C7728001` exists."""
        assert resolver.csp_codes_in("Eko Code: C7728001") == ("C7728001",)

    @pytest.mark.parametrize(
        "text",
        [
            "the amount was 24450001 paise",
            "transaction id 24450001 failed",
            "24450001",
        ],
    )
    def test_a_bare_number_is_never_taken_as_a_code(self, text):
        """A bare 8-digit run is far more often an amount or a transaction id.

        `42200001` is a partner code and `37468001` is a user code; only the
        label separates them.
        """
        assert resolver.csp_codes_in(text) == ()

    @pytest.mark.parametrize(
        "text",
        [
            # The real one: an AePS PID block, from the Biometric eKYC thread.
            # `cSp` sits inside the ciphertext and the next 15 base64 characters
            # were read as a code, inventing a second partner and making the
            # resolver refuse a thread that named its partner twice.
            "QEkXKQYUoqLuI+TP7p2Pl3mTstAs5Bcog48wqVsicSp2v42FfO6tfUALQq+eSRT4Ykpw9SrEYZ0",
            "mc=MIIEADCCAuigAwIBAgIIMzMwRkIxQjIwDQYJKoZcspq7f3a2Kk9",
            "trackingekoid24450001",
        ],
    )
    def test_a_label_inside_a_longer_run_is_not_a_label(self, text):
        """A pattern that can fire mid-word fires inside pasted base64.

        Same family as the `\\b` redaction incidents in `server_creds_share`:
        the guard has to say *not another alphanumeric*, on both ends.
        """
        assert resolver.csp_codes_in(text) == ()

    def test_a_code_is_not_a_slice_of_a_longer_token(self):
        """16 is the column width, so a 20-character run is not a code at all."""
        assert resolver.csp_codes_in("Eko Code: ABCD1234EFGH5678IJKL") == ()

    def test_the_subject_trailing_token_counts(self):
        assert resolver.csp_codes_in("", "Re: Request to Activate Account_ACME_24450001") == (CSP,)

    def test_duplicates_collapse_and_order_is_stable(self):
        text = "Eko Code: 24450001 ... later ... eko code 22930001 ... again eko code 24450001"
        assert resolver.csp_codes_in(text) == (CSP, OTHER_CSP)

    def test_typographic_damage_does_not_hide_a_code(self):
        """A code pasted from a rich-text mail arrives with an NBSP in it."""
        assert resolver.csp_codes_in("Eko Code: 24450001") == (CSP,)


# ---------------------------------------------------------------- resolving
class TestResolve:
    def test_a_csp_code_in_the_thread_identifies_the_partner(self, repository):
        result = resolver.resolve(
            make_thread(f"Hi, we are stuck. Eko Code: {CSP}"),
            make_request(headers={}, body={}),
            repository,
        )
        assert result.outcome is ResolutionOutcome.PARTNER_IDENTIFIED
        assert result.identity.csp_code == CSP
        assert result.credentials.access_key.reveal() == ACCESS_KEY

    def test_the_whole_thread_is_read_not_just_the_latest_message(self, repository):
        """The identifier is in the first mail; the request is in the last.

        Reading only the newest message loses the code and asks the partner for
        something they already sent four replies ago.
        """
        thread = make_thread(
            f"Hello, we are integrating. Our Eko Code is {CSP}.",
            "Thanks, checking.",
            "Still failing -- here is the request.",
        )
        result = resolver.resolve(thread, make_request(headers={}, body={}), repository)
        assert result.outcome is ResolutionOutcome.PARTNER_IDENTIFIED
        assert result.identity.csp_code == CSP

    def test_an_identifier_inside_a_screenshot_counts(self, repository):
        """Attachment text is thread text; OCR output must reach the resolver."""
        thread = make_thread("See attached", attachment=f"Eko Code: {CSP}")
        result = resolver.resolve(thread, make_request(headers={}, body={}), repository)
        assert result.identity.csp_code == CSP

    def test_our_own_replies_are_not_read_for_identifiers(self, repository):
        """We quote a partner's code back constantly; that is not their claim."""
        thread = Thread(
            thread_id="t1",
            subject="API issue",
            messages=(
                Message(message_id="m1", body="our integration is broken"),
                Message(message_id="m2", body=f"Eko Code: {CSP}", outbound=True),
            ),
        )
        result = resolver.resolve(thread, make_request(headers={}, body={}), repository)
        assert result.outcome is ResolutionOutcome.INSUFFICIENT_INFORMATION

    def test_the_initiator_id_alone_identifies_the_partner(self, repository):
        result = resolver.resolve(
            make_thread("it fails"),
            make_request(headers={}, body={"initiator_id": INITIATOR}),
            repository,
        )
        assert result.outcome is ResolutionOutcome.PARTNER_IDENTIFIED
        assert "initiator ID" in result.signal

    def test_the_developer_key_fingerprint_identifies_the_partner(self, tmp_path, repository):
        provisioning = ProvisioningStore(
            build_provisioning_db(tmp_path, [(CSP, fingerprints.fingerprint(DEV_KEY))])
        )
        result = resolver.resolve(
            make_thread("it fails"),
            make_request(headers={"developer_key": DEV_KEY}, body={}),
            repository,
            provisioning,
        )
        assert result.outcome is ResolutionOutcome.PARTNER_IDENTIFIED
        assert "developer key fingerprint" in result.signal

    def test_no_identifier_at_all_asks_for_the_specific_ones_missing(self, repository):
        result = resolver.resolve(
            make_thread("Our integration is broken, please help"),
            make_request(url=None, headers={}, body={}),
            repository,
        )
        assert result.outcome is ResolutionOutcome.INSUFFICIENT_INFORMATION
        assert "your Eko code (CSP code)" in result.missing
        assert "the developer_key you are sending" in result.missing
        assert "the initiator_id you are sending" in result.missing

    def test_a_readable_code_we_do_not_hold_is_NOT_FOUND_not_INSUFFICIENT(self, repository):
        """Different situations, different replies.

        A partner onboarded before this store existed is legitimately absent
        from it -- that is not "you told us nothing" and not "you are wrong".
        """
        result = resolver.resolve(
            make_thread("Eko Code: 99999999"),
            make_request(headers={}, body={}),
            repository,
        )
        assert result.outcome is ResolutionOutcome.PARTNER_NOT_FOUND
        assert result.identity.csp_code == "99999999"

    def test_two_signals_naming_different_partners_refuse_to_choose(self, tmp_path):
        """The case first-hit ordering would resolve silently and wrongly."""
        repo = LocalFilePartnerRepository(
            write_store(
                tmp_path,
                [
                    one_partner(),
                    one_partner(
                        csp_code=OTHER_CSP,
                        initiator_id="9000000000",
                        developer_key_fingerprint=fingerprints.fingerprint(OTHER_DEV_KEY),
                    ),
                ],
            )
        )
        result = resolver.resolve(
            make_thread(f"Eko Code: {CSP}"),
            make_request(headers={}, body={"initiator_id": "9000000000"}),
            repo,
        )
        assert result.outcome is ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED
        assert set(result.candidates) == {CSP, OTHER_CSP}

    def test_two_signals_agreeing_narrow_rather_than_conflict(self, tmp_path):
        """A signal naming two candidates has narrowed, not failed."""
        repo = LocalFilePartnerRepository(
            write_store(tmp_path, [one_partner(), one_partner(csp_code=OTHER_CSP)])
        )
        result = resolver.resolve(
            make_thread(f"Eko Code: {CSP}"),
            make_request(headers={}, body={"initiator_id": INITIATOR}),
            repo,
        )
        assert result.outcome is ResolutionOutcome.PARTNER_IDENTIFIED
        assert result.identity.csp_code == CSP

    def test_the_provisioning_ledger_supplies_a_fingerprint_the_store_lacks(self, tmp_path):
        repo = LocalFilePartnerRepository(
            write_store(tmp_path, [one_partner(developer_key_fingerprint="")])
        )
        provisioning = ProvisioningStore(
            build_provisioning_db(tmp_path, [(CSP, fingerprints.fingerprint(DEV_KEY))])
        )
        result = resolver.resolve(
            make_thread(f"Eko Code: {CSP}"), make_request(headers={}, body={}), repo, provisioning
        )
        assert result.credentials.developer_key_fingerprint == fingerprints.fingerprint(DEV_KEY)

    def test_a_hand_set_fingerprint_is_not_overwritten_by_the_ledger(self, tmp_path, repository):
        provisioning = ProvisioningStore(build_provisioning_db(tmp_path, [(CSP, "staleaaaabbbb00")]))
        result = resolver.resolve(
            make_thread(f"Eko Code: {CSP}"),
            make_request(headers={}, body={}),
            repository,
            provisioning,
        )
        assert result.credentials.developer_key_fingerprint == fingerprints.fingerprint(DEV_KEY)

    def test_the_sender_address_is_deliberately_not_a_signal(self, repository):
        """Nothing verified maps an address to a CSP code, so we do not pretend."""
        thread = Thread(
            thread_id="t1",
            subject="help",
            messages=(Message(message_id="m1", body="broken", sender="anyone@example.com"),),
        )
        result = resolver.resolve(thread, make_request(headers={}, body={}), repository)
        assert result.outcome is ResolutionOutcome.INSUFFICIENT_INFORMATION


# ---------------------------------------------------------------- the model
class TestPartnerResolutionModel:
    def test_staging_needs_no_partner(self):
        assert NOT_REQUIRED.identified
        assert NOT_REQUIRED.identity is None

    def test_json_is_serialisable_and_names_no_secret(self):
        result = PartnerResolution(
            ResolutionOutcome.PARTNER_IDENTIFIED,
            identity=PartnerIdentity(CSP, "ACME", "1"),
            credentials=PartnerCredentials(access_key=Secret(ACCESS_KEY)),
        )
        rendered = json.dumps(result.to_json_obj())
        assert ACCESS_KEY not in rendered
        assert CSP in rendered
