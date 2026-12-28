-- They slow every save and serve no search. A call's analysis is found by its unique constraint.
DROP INDEX IF EXISTS ix_calls_contact_number, ix_calls_patient_ref, ix_calls_client_ref,
    ix_call_analysis_call_id, ix_call_analysis_agent_id, ix_call_analysis_workflow_code;
SELECT 'six indexes deleted';
