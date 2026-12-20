-- ============================================================================
-- 109: EXPOSE REMAINING AI TABLES AS SERVICE-ROLE-ONLY PUBLIC VIEWS
-- ============================================================================
-- PostgREST only exposes the `public` schema (not `ai`), causing HTTP 406
-- PGRST106 errors on ai.execution_results, ai.org_preferences, ai.permissions,
-- and ai.validation_rules. Mirror the existing public.ai_* views (from earlier
-- migrations) with access restricted strictly to service_role.
-- ============================================================================

CREATE OR REPLACE VIEW public.ai_execution_results AS
SELECT * FROM ai.execution_results;

CREATE OR REPLACE VIEW public.ai_org_preferences AS
SELECT * FROM ai.org_preferences;

CREATE OR REPLACE VIEW public.ai_permissions AS
SELECT * FROM ai.permissions;

CREATE OR REPLACE VIEW public.ai_validation_rules AS
SELECT * FROM ai.validation_rules;

REVOKE ALL ON TABLE
  public.ai_execution_results,
  public.ai_org_preferences,
  public.ai_permissions,
  public.ai_validation_rules
FROM PUBLIC, anon, authenticated;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
  public.ai_execution_results,
  public.ai_org_preferences,
  public.ai_permissions,
  public.ai_validation_rules
TO service_role;
