-- Preserve the actual production role policy while admitting Engineering.
-- Do not infer legacy roles from the repository's fresh-install list.
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
LOCK TABLE public.users IN ACCESS EXCLUSIVE MODE;
DO $migration$
DECLARE
  role_attnum smallint;
  existing_name text;
  existing_expr text;
  existing_validated boolean;
BEGIN
  SELECT attnum INTO role_attnum FROM pg_attribute
    WHERE attrelid = 'public.users'::regclass AND attname = 'role' AND NOT attisdropped;
  IF role_attnum IS NULL THEN RAISE EXCEPTION 'users.role missing'; END IF;
  IF EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'public.users'::regclass AND contype = 'c'
      AND role_attnum = ANY(conkey)
      AND (conname <> 'users_role_check' OR cardinality(conkey) <> 1)
  ) THEN RAISE EXCEPTION 'Unexpected role constraint; inspect before migrating'; END IF;

  SELECT conname, pg_get_expr(conbin, conrelid), convalidated
  INTO existing_name, existing_expr, existing_validated
  FROM pg_constraint
  WHERE conrelid = 'public.users'::regclass
    AND contype = 'c' AND conname = 'users_role_check'
    AND role_attnum = ANY(conkey);

  IF NOT FOUND THEN
    -- Some older deployments have no role CHECK. Do not impose a new,
    -- static whitelist on their existing rows or future legacy operations.
    RAISE NOTICE 'No existing role CHECK; production role policy preserved.';
    RETURN;
  END IF;

  EXECUTE format('ALTER TABLE public.users DROP CONSTRAINT %I', existing_name);
  EXECUTE format(
    'ALTER TABLE public.users ADD CONSTRAINT %I CHECK ((%s) OR role = %L)%s',
    existing_name, existing_expr, 'engineering',
    CASE WHEN existing_validated THEN '' ELSE ' NOT VALID' END
  );
  RAISE NOTICE 'Existing role CHECK extended only for engineering.';
END
$migration$;
