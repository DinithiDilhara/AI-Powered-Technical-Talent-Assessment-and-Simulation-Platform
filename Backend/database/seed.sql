DO $$
DECLARE
    sample_assessment_id INTEGER;
    employer_id INTEGER;
BEGIN
    SELECT id
    INTO sample_assessment_id
    FROM assessments
    WHERE title = 'Software Engineering Intern — Basic Coding Assessment'
    ORDER BY id
    LIMIT 1;

    IF sample_assessment_id IS NULL THEN
        SELECT id
        INTO employer_id
        FROM users
        WHERE role = 'employer'
        ORDER BY id
        LIMIT 1;

        IF employer_id IS NULL THEN
            RAISE NOTICE 'Skipping sample assessment seed: no employer account exists';
            RETURN;
        END IF;

        INSERT INTO assessments (
            title,
            description,
            technical_role,
            difficulty,
            duration,
            created_by,
            status
        )
        VALUES (
            'Software Engineering Intern — Basic Coding Assessment',
            'A foundational coding assessment for software engineering interns.',
            'SE Intern',
            'easy',
            30,
            employer_id,
            'published'
        )
        RETURNING id INTO sample_assessment_id;
    END IF;

    IF NOT EXISTS (
        SELECT 1
        FROM assessment_tasks
        WHERE assessment_id = sample_assessment_id
          AND title = 'Find Duplicate Numbers'
    ) THEN
        INSERT INTO assessment_tasks (
            assessment_id,
            title,
            description,
            task_type,
            difficulty,
            instructions,
            maximum_score,
            time_limit_seconds
        )
        VALUES (
            sample_assessment_id,
            'Find Duplicate Numbers',
            'Write a program to identify all duplicate numbers in a given integer array.',
            'coding',
            'easy',
            'Example input: [1, 2, 3, 2, 4, 5, 1]' || E'\n'
                || 'Expected output: [1, 2]',
            100,
            1800
        );
    END IF;
END;
$$;

DO $$
DECLARE
    v_assessment_id INTEGER;
    v_task_id INTEGER;
BEGIN
    SELECT id INTO v_assessment_id
    FROM assessments
    WHERE title = 'Software Engineering Intern — Basic Coding Assessment'
    ORDER BY id LIMIT 1;
    IF v_assessment_id IS NULL THEN
        RETURN;
    END IF;

    INSERT INTO assessment_tasks (
        assessment_id, title, description, task_type, difficulty,
        instructions, maximum_score, time_limit_seconds
    )
    SELECT v_assessment_id, 'Two Sum',
           'Given an integer array and a target, return indices of two distinct elements that sum to the target.',
           'coding', 'easy',
           'Read one JSON array and target from standard input. Print a JSON array containing the two indices.',
           100, 1800
    WHERE NOT EXISTS (
        SELECT 1 FROM assessment_tasks
        WHERE assessment_tasks.assessment_id = v_assessment_id AND title = 'Two Sum'
    );

    SELECT id INTO v_task_id
    FROM assessment_tasks
    WHERE assessment_tasks.assessment_id = v_assessment_id AND title = 'Two Sum'
    ORDER BY id LIMIT 1;

    INSERT INTO coding_task_evaluation_configs
        (task_id, programming_language, runtime, entry_point, time_limit_seconds,
         memory_limit_mb, maximum_score, evaluation_mode, rubric_version)
    VALUES (v_task_id, 'python', 'python:3.12-alpine', 'main.py', 30, 256, 100,
            'test_based', 'deterministic-v1')
    ON CONFLICT (task_id) DO NOTHING;

    INSERT INTO coding_task_starter_files (task_id, path, content, sort_order)
    VALUES (v_task_id, 'main.py',
            'import sys' || E'\n' ||
            'import json' || E'\n\n' ||
            'def two_sum(numbers, target):' || E'\n' ||
            '    # TODO: return two distinct indices' || E'\n' ||
            '    return []' || E'\n\n' ||
            'if __name__ == "__main__":' || E'\n' ||
            '    data = json.loads(sys.stdin.read())' || E'\n' ||
            '    print(json.dumps(two_sum(data["numbers"], data["target"])))',
            0)
    ON CONFLICT (task_id, path) DO NOTHING;

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'basic two sum', 'A basic pair',
           'public', '{"numbers":[2,7,11,15],"target":9}'::jsonb,
           '[0,1]'::jsonb, 'json_exact', 30, 10, 1, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'basic two sum');

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden negative pair', 'Negative values',
           'hidden', '{"numbers":[-3,4,3,90],"target":0}'::jsonb,
           '[0,2]'::jsonb, 'json_exact', 30, 10, 2, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden negative pair');

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden no solution', 'No valid pair',
           'hidden', '{"numbers":[1,2,3],"target":20}'::jsonb,
           '[]'::jsonb, 'json_exact', 20, 10, 3, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden no solution');

    INSERT INTO assessment_tasks (
        assessment_id, title, description, task_type, difficulty,
        instructions, maximum_score, time_limit_seconds
    )
    SELECT v_assessment_id, 'Balanced Parentheses',
           'Determine whether a string containing parentheses is balanced.',
           'coding', 'easy',
           'Read one JSON string from standard input. Print true for balanced parentheses and false otherwise.',
           100, 1800
    WHERE NOT EXISTS (
        SELECT 1 FROM assessment_tasks
        WHERE assessment_tasks.assessment_id = v_assessment_id AND title = 'Balanced Parentheses'
    );

    SELECT id INTO v_task_id
    FROM assessment_tasks
    WHERE assessment_tasks.assessment_id = v_assessment_id AND title = 'Balanced Parentheses'
    ORDER BY id LIMIT 1;

    INSERT INTO coding_task_evaluation_configs
        (task_id, programming_language, runtime, entry_point, time_limit_seconds,
         memory_limit_mb, maximum_score, evaluation_mode, rubric_version)
    VALUES (v_task_id, 'python', 'python:3.12-alpine', 'main.py', 30, 256, 100,
            'test_based', 'deterministic-v1')
    ON CONFLICT (task_id) DO NOTHING;

    INSERT INTO coding_task_starter_files (task_id, path, content, sort_order)
    VALUES (v_task_id, 'main.py',
            'import sys' || E'\n' ||
            'import json' || E'\n\n' ||
            'def is_balanced(value):' || E'\n' ||
            '    # TODO: implement balanced-parenthesis validation' || E'\n' ||
            '    return False' || E'\n\n' ||
            'if __name__ == "__main__":' || E'\n' ||
            '    value = json.loads(sys.stdin.read())' || E'\n' ||
            '    print("true" if is_balanced(value) else "false")',
            0)
    ON CONFLICT (task_id, path) DO NOTHING;

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'simple balanced', 'A simple pair',
           'public', '"()"'::jsonb, 'true'::jsonb,
           'json_exact', 30, 10, 1, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'simple balanced');

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden nested', 'Nested parentheses',
           'hidden', '"(()())"'::jsonb, 'true'::jsonb,
           'json_exact', 30, 10, 2, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden nested');

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden invalid order', 'Invalid closing sequence',
           'hidden', '"(()))("'::jsonb, 'false'::jsonb,
           'json_exact', 20, 10, 3, TRUE
    WHERE NOT EXISTS (SELECT 1 FROM coding_task_test_cases WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden invalid order');
END;
$$;

-- Member 3 sample coding evaluations. These inserts are idempotent and do not
-- alter assessments or tasks that already have the same title.
DO $$
DECLARE
    v_assessment_id INTEGER;
    v_task_id INTEGER;
BEGIN
    SELECT id INTO v_assessment_id
    FROM assessments
    WHERE title = 'Software Engineering Intern — Basic Coding Assessment'
    ORDER BY id LIMIT 1;

    IF v_assessment_id IS NULL THEN
        RETURN;
    END IF;

    SELECT id INTO v_task_id
    FROM assessment_tasks
    WHERE assessment_tasks.assessment_id = v_assessment_id AND title = 'Find Duplicate Numbers'
    ORDER BY id LIMIT 1;

    IF v_task_id IS NULL THEN
        RETURN;
    END IF;

    INSERT INTO coding_task_evaluation_configs
        (task_id, programming_language, runtime, entry_point, time_limit_seconds,
         memory_limit_mb, maximum_score, evaluation_mode, rubric_version)
    VALUES
        (v_task_id, 'python', 'python:3.12-alpine', 'main.py', 30, 256, 100,
         'test_based', 'deterministic-v1')
    ON CONFLICT (task_id) DO NOTHING;

    INSERT INTO coding_task_starter_files (task_id, path, content, sort_order)
    VALUES (
        v_task_id,
        'main.py',
        'import sys' || E'\n' ||
        'import json' || E'\n\n' ||
        'def find_duplicates(values):' || E'\n' ||
        '    # TODO: return duplicate values in ascending order' || E'\n' ||
        '    return []' || E'\n\n' ||
        'if __name__ == "__main__":' || E'\n' ||
        '    values = json.loads(sys.stdin.read())' || E'\n' ||
        '    print(json.dumps(find_duplicates(values)))',
        0
    )
    ON CONFLICT (task_id, path) DO NOTHING;

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'basic duplicates', 'Two duplicate values in ascending order',
           'public', '[4,3,2,7,8,2,3,1]'::jsonb, '[2,3]'::jsonb,
           'json_exact', 20, 10, 1, TRUE
    WHERE NOT EXISTS (
        SELECT 1 FROM coding_task_test_cases
        WHERE coding_task_test_cases.task_id = v_task_id AND name = 'basic duplicates'
    );

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'no duplicates', 'An array without repeated values',
           'public', '[1,2,3,4]'::jsonb, '[]'::jsonb,
           'json_exact', 10, 10, 2, TRUE
    WHERE NOT EXISTS (
        SELECT 1 FROM coding_task_test_cases
        WHERE coding_task_test_cases.task_id = v_task_id AND name = 'no duplicates'
    );

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden negatives', 'Hidden negative and repeated values',
           'hidden', '[-5,-1,-5,-3,-1]'::jsonb, '[-5,-1]'::jsonb,
           'json_exact', 20, 10, 3, TRUE
    WHERE NOT EXISTS (
        SELECT 1 FROM coding_task_test_cases
        WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden negatives'
    );

    INSERT INTO coding_task_test_cases
        (task_id, name, description, visibility, input_json, expected_output_json,
         comparison_rule, weight, timeout_seconds, sort_order, is_active)
    SELECT v_task_id, 'hidden empty', 'Hidden empty array edge case',
           'hidden', '[]'::jsonb, '[]'::jsonb,
           'json_exact', 10, 10, 4, TRUE
    WHERE NOT EXISTS (
        SELECT 1 FROM coding_task_test_cases
        WHERE coding_task_test_cases.task_id = v_task_id AND name = 'hidden empty'
    );
END;
$$;
