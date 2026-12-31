-- Explicit, additive engineering role migration. Execute as a pre-deployment step only.
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
LOCK TABLE public.users IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE role_attnum smallint;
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
END $$;
ALTER TABLE public.users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE public.users ADD CONSTRAINT users_role_check
  CHECK (role IN ('admin','intake','rep','executive','billing','system','engineering'));
