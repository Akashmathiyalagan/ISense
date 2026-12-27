"""Stage 2.13 closure hardening: RAG composite ownership FK & controlled audit archival.

Revision ID: 0003_stage2_13_closure_hardening
Revises: 0002_stage2_13_complete_schema
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op

revision = "0003_stage2_13_closure_hardening"
down_revision = "0002_stage2_13_complete_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Task 3: Composite tenant ownership constraint on rag_conversations -> rag_messages (idempotent for fresh Base.metadata.create_all runs)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_rag_conv_user_id') THEN
                ALTER TABLE public.rag_conversations
                    ADD CONSTRAINT uq_rag_conv_user_id UNIQUE (user_id, id);
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_rag_msg_user_conv') THEN
                ALTER TABLE public.rag_messages
                    ADD CONSTRAINT fk_rag_msg_user_conv FOREIGN KEY (user_id, conversation_id)
                    REFERENCES public.rag_conversations (user_id, id) ON DELETE CASCADE;
            END IF;
        END $$;
        """
    )

    # 2. Task 4: Restricted archival role + SECURITY DEFINER controlled archival function
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'isense_archiver') THEN
                CREATE ROLE isense_archiver NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION;
            END IF;
        END $$;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.archive_audit_segment_fn(
            p_chain_identity TEXT,
            p_cutoff_seq BIGINT,
            p_segment_id TEXT
        )
        RETURNS TABLE(
            archived_count BIGINT,
            checkpoint_id BIGINT,
            start_seq BIGINT,
            end_seq BIGINT,
            first_prev_hash TEXT,
            last_event_hash TEXT,
            segment_checksum TEXT
        )
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_lock_key BIGINT;
            v_min_seq BIGINT;
            v_max_seq BIGINT;
            v_count BIGINT;
            v_first_prev TEXT;
            v_last_hash TEXT;
            v_expected_prev TEXT;
            v_checksum TEXT;
            v_held_count BIGINT;
            v_cp_id BIGINT;
            v_row RECORD;
        BEGIN
            IF p_chain_identity = 'AUDIT_EVENTS' THEN
                v_lock_key := 1001;
            ELSIF p_chain_identity = 'BUSINESS' THEN
                v_lock_key := 1002;
            ELSIF p_chain_identity = 'SECURITY' THEN
                v_lock_key := 1003;
            ELSE
                RAISE EXCEPTION 'INVALID_CHAIN_IDENTITY: %', p_chain_identity;
            END IF;

            PERFORM pg_advisory_xact_lock(v_lock_key);

            -- Idempotency check
            IF EXISTS (SELECT 1 FROM public.audit_archived_segments WHERE id = p_segment_id) THEN
                RAISE EXCEPTION 'SEGMENT_ALREADY_ARCHIVED: %', p_segment_id;
            END IF;

            SELECT c.last_archived_event_hash
            INTO v_expected_prev
            FROM public.audit_chain_checkpoints c
            WHERE c.chain_identity = p_chain_identity
            ORDER BY c.id DESC
            LIMIT 1;

            IF v_expected_prev IS NULL THEN
                v_expected_prev := repeat('0', 64);
            END IF;

            IF p_chain_identity = 'AUDIT_EVENTS' THEN
                SELECT MIN(seq), MAX(seq), COUNT(*)
                INTO v_min_seq, v_max_seq, v_count
                FROM public.audit_events WHERE seq <= p_cutoff_seq;

                IF v_count = 0 OR v_min_seq IS NULL THEN
                    RAISE EXCEPTION 'NO_ELIGIBLE_ROWS';
                END IF;

                SELECT COUNT(*) INTO v_held_count
                FROM public.legal_holds lh
                JOIN public.audit_events ae ON (
                    lh.audit_event_seq = ae.seq
                    OR lh.user_id = ae.actor_id
                )
                WHERE lh.active = TRUE AND ae.seq <= p_cutoff_seq;

                IF v_held_count > 0 THEN
                    RAISE EXCEPTION 'LEGAL_HOLD_ACTIVE';
                END IF;

                FOR v_row IN SELECT seq, prev_hash, event_hash FROM public.audit_events WHERE seq <= p_cutoff_seq ORDER BY seq ASC LOOP
                    IF v_first_prev IS NULL THEN
                        v_first_prev := v_row.prev_hash;
                        IF v_row.prev_hash != v_expected_prev AND v_row.prev_hash NOT IN ('GENESIS', 'GENESIS_BUSINESS', 'GENESIS_SECURITY') THEN
                            RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                        END IF;
                    ELSIF v_row.prev_hash != v_expected_prev THEN
                        RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                    END IF;
                    v_expected_prev := v_row.event_hash;
                    v_last_hash := v_row.event_hash;
                END LOOP;

                SELECT encode(sha256(convert_to(string_agg(seq::TEXT || ':' || event_hash, '|' ORDER BY seq ASC), 'UTF8')), 'hex')
                INTO v_checksum
                FROM public.audit_events WHERE seq <= p_cutoff_seq;

                INSERT INTO public.audit_chain_checkpoints(chain_identity, last_archived_seq, last_archived_event_hash, created_at)
                VALUES (p_chain_identity, v_max_seq, v_last_hash, NOW())
                RETURNING id INTO v_cp_id;

                INSERT INTO public.audit_archived_segments(id, chain_identity, start_seq, end_seq, first_prev_hash, last_event_hash, segment_checksum, checkpoint_id, archived_at, verification_status)
                VALUES (p_segment_id, p_chain_identity, v_min_seq, v_max_seq, v_first_prev, v_last_hash, COALESCE(v_checksum, v_last_hash), v_cp_id, NOW(), 'VERIFIED');

                DELETE FROM public.audit_events WHERE seq <= p_cutoff_seq;

            ELSIF p_chain_identity = 'BUSINESS' THEN
                SELECT MIN(seq), MAX(seq), COUNT(*)
                INTO v_min_seq, v_max_seq, v_count
                FROM public.business_audit_events WHERE seq <= p_cutoff_seq;

                IF v_count = 0 OR v_min_seq IS NULL THEN
                    RAISE EXCEPTION 'NO_ELIGIBLE_ROWS';
                END IF;

                SELECT COUNT(*) INTO v_held_count
                FROM public.legal_holds lh
                JOIN public.business_audit_events be ON (
                    lh.business_audit_event_id = be.event_id
                    OR lh.user_id = be.actor_id
                    OR lh.application_id = be.application_id
                    OR lh.document_id = be.document_id
                )
                WHERE lh.active = TRUE AND be.seq <= p_cutoff_seq;

                IF v_held_count > 0 THEN
                    RAISE EXCEPTION 'LEGAL_HOLD_ACTIVE';
                END IF;

                FOR v_row IN SELECT seq, prev_hash, event_hash FROM public.business_audit_events WHERE seq <= p_cutoff_seq ORDER BY seq ASC LOOP
                    IF v_first_prev IS NULL THEN
                        v_first_prev := v_row.prev_hash;
                        IF v_row.prev_hash != v_expected_prev AND v_row.prev_hash NOT IN ('GENESIS', 'GENESIS_BUSINESS', 'GENESIS_SECURITY') THEN
                            RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                        END IF;
                    ELSIF v_row.prev_hash != v_expected_prev THEN
                        RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                    END IF;
                    v_expected_prev := v_row.event_hash;
                    v_last_hash := v_row.event_hash;
                END LOOP;

                SELECT encode(sha256(convert_to(string_agg(seq::TEXT || ':' || event_hash, '|' ORDER BY seq ASC), 'UTF8')), 'hex')
                INTO v_checksum
                FROM public.business_audit_events WHERE seq <= p_cutoff_seq;

                INSERT INTO public.audit_chain_checkpoints(chain_identity, last_archived_seq, last_archived_event_hash, created_at)
                VALUES (p_chain_identity, v_max_seq, v_last_hash, NOW())
                RETURNING id INTO v_cp_id;

                INSERT INTO public.audit_archived_segments(id, chain_identity, start_seq, end_seq, first_prev_hash, last_event_hash, segment_checksum, checkpoint_id, archived_at, verification_status)
                VALUES (p_segment_id, p_chain_identity, v_min_seq, v_max_seq, v_first_prev, v_last_hash, v_checksum, v_cp_id, NOW(), 'VERIFIED');

                DELETE FROM public.business_audit_events WHERE seq <= p_cutoff_seq;

            ELSE
                SELECT MIN(seq), MAX(seq), COUNT(*)
                INTO v_min_seq, v_max_seq, v_count
                FROM public.security_events WHERE seq <= p_cutoff_seq;

                IF v_count = 0 OR v_min_seq IS NULL THEN
                    RAISE EXCEPTION 'NO_ELIGIBLE_ROWS';
                END IF;

                SELECT COUNT(*) INTO v_held_count
                FROM public.legal_holds lh
                JOIN public.security_events se ON (
                    lh.security_event_id = se.event_id
                    OR lh.user_id = se.actor_id
                    OR lh.application_id = se.application_id
                    OR lh.document_id = se.document_id
                )
                WHERE lh.active = TRUE AND se.seq <= p_cutoff_seq;

                IF v_held_count > 0 THEN
                    RAISE EXCEPTION 'LEGAL_HOLD_ACTIVE';
                END IF;

                FOR v_row IN SELECT seq, prev_hash, event_hash FROM public.security_events WHERE seq <= p_cutoff_seq ORDER BY seq ASC LOOP
                    IF v_first_prev IS NULL THEN
                        v_first_prev := v_row.prev_hash;
                        IF v_row.prev_hash != v_expected_prev AND v_row.prev_hash NOT IN ('GENESIS', 'GENESIS_BUSINESS', 'GENESIS_SECURITY') THEN
                            RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                        END IF;
                    ELSIF v_row.prev_hash != v_expected_prev THEN
                        RAISE EXCEPTION 'CHAIN_TAMPERED_AT_SEQ: %', v_row.seq;
                    END IF;
                    v_expected_prev := v_row.event_hash;
                    v_last_hash := v_row.event_hash;
                END LOOP;

                SELECT encode(sha256(convert_to(string_agg(seq::TEXT || ':' || event_hash, '|' ORDER BY seq ASC), 'UTF8')), 'hex')
                INTO v_checksum
                FROM public.security_events WHERE seq <= p_cutoff_seq;

                INSERT INTO public.audit_chain_checkpoints(chain_identity, last_archived_seq, last_archived_event_hash, created_at)
                VALUES (p_chain_identity, v_max_seq, v_last_hash, NOW())
                RETURNING id INTO v_cp_id;

                INSERT INTO public.audit_archived_segments(id, chain_identity, start_seq, end_seq, first_prev_hash, last_event_hash, segment_checksum, checkpoint_id, archived_at, verification_status)
                VALUES (p_segment_id, p_chain_identity, v_min_seq, v_max_seq, v_first_prev, v_last_hash, v_checksum, v_cp_id, NOW(), 'VERIFIED');

                DELETE FROM public.security_events WHERE seq <= p_cutoff_seq;
            END IF;

            RETURN QUERY SELECT v_count, v_cp_id, v_min_seq, v_max_seq, v_first_prev, v_last_hash, v_checksum;
        END;
        $$;

        REVOKE ALL ON FUNCTION public.archive_audit_segment_fn(TEXT, BIGINT, TEXT) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.archive_audit_segment_fn(TEXT, BIGINT, TEXT) TO isense_archiver;
        """
    )


def downgrade() -> None:
    op.execute("REVOKE ALL ON FUNCTION public.archive_audit_segment_fn(TEXT, BIGINT, TEXT) FROM isense_archiver;")
    op.execute("DROP FUNCTION IF EXISTS public.archive_audit_segment_fn(TEXT, BIGINT, TEXT);")
    op.drop_constraint("fk_rag_msg_user_conv", "rag_messages", type_="foreignkey")
    op.drop_constraint("uq_rag_conv_user_id", "rag_conversations", type_="unique")
