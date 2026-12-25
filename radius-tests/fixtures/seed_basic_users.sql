-- Users for test_radius_auth.py and test_radius_vsa.py.
--   testuser            -> Access-Accept, no privilege attribute
--   testuser_privileged -> Access-Accept with Cisco-AVPair shell:priv-lvl=15
-- Both tests send NAS-IP-Address 127.0.0.1.
--
-- Intended for the ephemeral docker-compose.test.yml database. The NAS row is
-- inserted only if its address does not exist yet (nas.nasname is not unique,
-- see #98).

START TRANSACTION;

DELETE FROM access_policy_assignments WHERE username IN ('testuser', 'testuser_privileged');
DELETE FROM radcheck WHERE username IN ('testuser', 'testuser_privileged');
DELETE FROM radgroupreply WHERE groupname IN ('grp_test_basic', 'grp_test_privileged');

INSERT INTO radcheck (username, attribute, op, value) VALUES
('testuser', 'Cleartext-Password', ':=', 'testpassword'),
('testuser_privileged', 'Cleartext-Password', ':=', 'testpassword');

INSERT INTO radgroupreply (groupname, attribute, op, value) VALUES
('grp_test_basic', 'Reply-Message', ':=', 'TEST-BASIC'),
('grp_test_privileged', 'Cisco-AVPair', ':=', 'shell:priv-lvl=15');

-- target_key follows AccessPolicyAssignment.compute_target_key() in the backend.
INSERT INTO access_policy_assignments
    (username, target_key, nas_ip, radius_group, privilege_level, is_active)
VALUES
    ('testuser', SHA2('8:testuser|9:127.0.0.1|4:None|4:None|4:None|4:None|4:None|4:None', 256), '127.0.0.1', 'grp_test_basic', '1', 1),
    ('testuser_privileged', SHA2('19:testuser_privileged|9:127.0.0.1|4:None|4:None|4:None|4:None|4:None|4:None', 256), '127.0.0.1', 'grp_test_privileged', '15', 1);

INSERT INTO nas (nasname, shortname, type, secret, description)
SELECT '127.0.0.1', 'basic-test-runner', 'other', 'testing123', 'Basic test runner NAS client'
FROM DUAL WHERE NOT EXISTS (SELECT 1 FROM nas WHERE nasname = '127.0.0.1');

COMMIT;
