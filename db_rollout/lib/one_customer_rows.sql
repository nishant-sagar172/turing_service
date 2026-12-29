-- Writes the SQL that adds one customer's rows to another database: run on the working copy, its output is run on the new
-- database. The same file in Turing and the WhatsApp service. move_customer.sh first fills, in the schema rollout_move:
--   target (tbl, col)                       the new database's columns
--   rows_of (tbl, cond, shared, before_sql) which rows are the customer's. Tables linked to one named here are found by
--                                           their links. shared: a list customers share, what is there already is kept
--   ignored (tbl)                           not brought over
-- A table nobody decided on stops it. The output ends with COMMIT: cut short, it changes nothing.
\set ON_ERROR_STOP on
\pset format unaligned
\pset tuples_only on
SET client_min_messages = warning;
SET search_path = public;

DO $$
DECLARE
    item record;
    has_rows boolean;
    undecided text := '';
    step int := 0;
BEGIN
    ALTER TABLE rollout_move.rows_of ADD pos int, ADD row_count bigint, ADD cols text,
        ADD staged boolean GENERATED ALWAYS AS (shared OR before_sql IS NOT NULL) STORED,
        ADD into_table text GENERATED ALWAYS AS (CASE WHEN shared OR before_sql IS NOT NULL THEN 'in_' ELSE 'public.' END || tbl) STORED;
    LOOP
        INSERT INTO rollout_move.rows_of (tbl, cond)
        SELECT DISTINCT ON (child.relname) child.relname,
               format('(%s) IN (SELECT %s FROM public.%I WHERE %s)',
                      (SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY k.n) FROM unnest(f.conkey) WITH ORDINALITY k(num, n)
                         JOIN pg_attribute a ON a.attrelid = f.conrelid AND a.attnum = k.num),
                      (SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY k.n) FROM unnest(f.confkey) WITH ORDINALITY k(num, n)
                         JOIN pg_attribute a ON a.attrelid = f.confrelid AND a.attnum = k.num),
                      parent.tbl, parent.cond)
          FROM pg_constraint f
          JOIN pg_class child ON child.oid = f.conrelid
          JOIN pg_class above ON above.oid = f.confrelid
          JOIN rollout_move.rows_of parent ON parent.tbl = above.relname AND NOT parent.shared
         WHERE f.contype = 'f' AND f.connamespace = 'public'::regnamespace
           AND child.relname NOT IN (SELECT tbl FROM rollout_move.rows_of UNION SELECT tbl FROM rollout_move.ignored)
         ORDER BY child.relname, f.conname;
        EXIT WHEN NOT FOUND;
    END LOOP;

    FOR item IN SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
                    AND c.relname NOT IN (SELECT tbl FROM rollout_move.rows_of UNION SELECT tbl FROM rollout_move.ignored)
    LOOP
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%I)', item.relname) INTO has_rows;
        IF has_rows THEN undecided := undecided || ' ' || item.relname; END IF;
    END LOOP;
    IF undecided <> '' THEN
        RAISE EXCEPTION 'whose rows are these? Decide in move_customer.sh:%', undecided;
    END IF;

    -- a table after those it points to
    LOOP
        step := step + 1;
        UPDATE rollout_move.rows_of r SET pos = step
         WHERE r.pos IS NULL AND NOT EXISTS (
               SELECT 1 FROM pg_constraint f JOIN pg_class child ON child.oid = f.conrelid JOIN pg_class above ON above.oid = f.confrelid
                 JOIN rollout_move.rows_of parent ON parent.tbl = above.relname
                WHERE f.contype = 'f' AND f.connamespace = 'public'::regnamespace AND child.relname = r.tbl
                  AND above.relname <> r.tbl AND parent.pos IS NULL);
        EXIT WHEN NOT FOUND;
    END LOOP;
    IF EXISTS (SELECT 1 FROM rollout_move.rows_of WHERE pos IS NULL) THEN
        RAISE EXCEPTION 'tables that point to each other: %', (SELECT string_agg(tbl, ' ') FROM rollout_move.rows_of WHERE pos IS NULL);
    END IF;

    FOR item IN SELECT * FROM rollout_move.rows_of LOOP
        EXECUTE format('SELECT count(*) FROM public.%I WHERE %s', item.tbl, item.cond) INTO step;
        UPDATE rollout_move.rows_of SET row_count = step WHERE tbl = item.tbl;
    END LOOP;
    UPDATE rollout_move.rows_of r
       SET cols = (SELECT string_agg(quote_ident(c.column_name), ', ' ORDER BY c.ordinal_position)
                     FROM information_schema.columns c JOIN rollout_move.target t ON t.tbl = c.table_name AND t.col = c.column_name
                    WHERE c.table_schema = 'public' AND c.table_name = r.tbl AND c.is_generated = 'NEVER');

    -- what the new version has no place for: named, and still in the old database
    CREATE TABLE rollout_move.left_behind (what text);
    INSERT INTO rollout_move.left_behind
    SELECT tbl || ' (' || row_count || ')' FROM rollout_move.rows_of WHERE cols IS NULL AND row_count > 0 AND NOT shared;
    FOR item IN SELECT r.tbl, r.cond, c.column_name, coalesce(c.column_default, 'NULL') AS standard FROM rollout_move.rows_of r
                   JOIN information_schema.columns c ON c.table_schema = 'public' AND c.table_name = r.tbl AND c.is_generated = 'NEVER'
                  WHERE r.cols IS NOT NULL AND NOT r.shared AND r.row_count > 0
                    AND NOT EXISTS (SELECT 1 FROM rollout_move.target t WHERE t.tbl = r.tbl AND t.col = c.column_name)
    LOOP
        EXECUTE format('SELECT EXISTS (SELECT 1 FROM public.%1$I WHERE (%2$s) AND %3$I IS NOT NULL AND %3$I::text IS DISTINCT FROM (%4$s)::text)',
                       item.tbl, item.cond, item.column_name, item.standard) INTO has_rows;
        IF has_rows THEN INSERT INTO rollout_move.left_behind VALUES (item.tbl || '.' || item.column_name); END IF;
    END LOOP;
END $$;

\echo '\\set ON_ERROR_STOP on'
\echo 'BEGIN;'
\echo 'SET LOCAL search_path = public, pg_temp;'
SELECT line.sql
  FROM rollout_move.rows_of r
 CROSS JOIN LATERAL (VALUES
    (1, CASE WHEN staged THEN format('SELECT %L', format('CREATE TEMP TABLE in_%1$s (LIKE public.%1$s) ON COMMIT DROP;', tbl)) END),
    (2, format('SELECT %L', format('COPY %s (%s) FROM STDIN;', into_table, cols))),
    (3, format('COPY (SELECT %s FROM public.%I WHERE %s) TO STDOUT', cols, tbl, cond)),
    (4, format('SELECT %L', '\.')),
    (5, CASE WHEN before_sql IS NOT NULL THEN format('SELECT %L', before_sql) END),
    (6, CASE WHEN staged THEN format('SELECT %L', format('INSERT INTO public.%1$s (%2$s) SELECT %2$s FROM in_%1$s%3$s;', tbl, cols,
                                     CASE WHEN shared THEN ' ON CONFLICT DO NOTHING' ELSE '' END)) END),
    (7, CASE WHEN NOT shared THEN format('SELECT %L', format(
            'DO $check$ BEGIN IF (SELECT count(*) FROM public.%I WHERE %s) <> %s THEN RAISE EXCEPTION ''%s: not every row arrived''; END IF; END $check$;',
            tbl, cond, row_count, tbl)) END)
  ) AS line (n, sql)
 WHERE r.cols IS NOT NULL AND r.row_count > 0 AND line.sql IS NOT NULL
 ORDER BY r.pos, r.tbl, line.n
\gexec
\echo 'COMMIT;'
