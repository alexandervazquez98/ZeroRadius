-- FreeRADIUS schema with ISO 27001:2022 compliance enhancements
-- Updated: 2026-04-09 (syslog-compliance: Phase 2 - syslog_events table)

CREATE TABLE IF NOT EXISTS radcheck (
  id int(11) unsigned NOT NULL auto_increment,
  username varchar(64) NOT NULL default '',
  attribute varchar(64)  NOT NULL default '',
  op char(2) NOT NULL DEFAULT '==',
  value varchar(253) NOT NULL default '',
  PRIMARY KEY  (id),
  KEY username (username(32))
);

CREATE TABLE IF NOT EXISTS radreply (
  id int(11) unsigned NOT NULL auto_increment,
  username varchar(64) NOT NULL default '',
  attribute varchar(64) NOT NULL default '',
  op char(2) NOT NULL DEFAULT '=',
  value varchar(253) NOT NULL default '',
  PRIMARY KEY  (id),
  KEY username (username(32))
);

CREATE TABLE IF NOT EXISTS radusergroup (
  username varchar(64) NOT NULL default '',
  groupname varchar(64) NOT NULL default '',
  priority int(11) NOT NULL default '1',
  KEY username (username(32))
);

CREATE TABLE IF NOT EXISTS radgroupcheck (
  id int(11) unsigned NOT NULL auto_increment,
  groupname varchar(64) NOT NULL default '',
  attribute varchar(64)  NOT NULL default '',
  op char(2) NOT NULL DEFAULT '==',
  value varchar(253)  NOT NULL default '',
  PRIMARY KEY  (id),
  KEY groupname (groupname(32))
);

CREATE TABLE IF NOT EXISTS radgroupreply (
  id int(11) unsigned NOT NULL auto_increment,
  groupname varchar(64) NOT NULL default '',
  attribute varchar(64)  NOT NULL default '',
  op char(2) NOT NULL DEFAULT '=',
  value varchar(253)  NOT NULL default '',
  PRIMARY KEY  (id),
  KEY groupname (groupname(32))
);

CREATE TABLE IF NOT EXISTS nas (
  id int(10) NOT NULL auto_increment,
  nasname varchar(128) NOT NULL,
  shortname varchar(32),
  type varchar(30) DEFAULT 'other',
  ports int(5),
  secret varchar(60) DEFAULT 'secret' NOT NULL,
  server varchar(64),
  community varchar(50),
  description varchar(200) DEFAULT 'RADIUS Client',
  category_id int(11) NULL DEFAULT NULL,
  PRIMARY KEY (id),
  KEY nasname (nasname),
  KEY fk_nas_category (category_id)
);

-- T08: radacct enhanced with nasidentifier, privilege_level, vendor_reply_attrs (ISO 27001 A.8.15)
CREATE TABLE IF NOT EXISTS radacct (
  radacctid bigint(21) NOT NULL auto_increment,
  acctsessionid varchar(64) NOT NULL default '',
  acctuniqueid varchar(32) NOT NULL default '',
  username varchar(64) NOT NULL default '',
  groupname varchar(64) NOT NULL default '',
  realm varchar(64) default '',
  nasipaddress varchar(15) NOT NULL default '',
  nasidentifier varchar(64) default NULL,
  nasportid varchar(15) default NULL,
  nasporttype varchar(32) default NULL,
  privilege_level varchar(32) default NULL,
  vendor_reply_attrs JSON default NULL,
  acctstarttime datetime NULL default NULL,
  acctupdatetime datetime NULL default NULL,
  acctstoptime datetime NULL default NULL,
  acctinterval int(12) default NULL,
  acctsessiontime int(12) unsigned default NULL,
  acctauthentic varchar(32) default NULL,
  connectinfo_start varchar(50) default NULL,
  connectinfo_stop varchar(50) default NULL,
  acctinputoctets bigint(20) default NULL,
  acctoutputoctets bigint(20) default NULL,
  calledstationid varchar(50) NOT NULL default '',
  callingstationid varchar(50) NOT NULL default '',
  acctterminatecause varchar(32) NOT NULL default '',
  servicetype varchar(32) default NULL,
  framedprotocol varchar(32) default NULL,
  framedipaddress varchar(15) NOT NULL default '',
  -- FreeRADIUS node (NODE_NAME) that wrote the row; NULL before node identity
  node_name varchar(64) default NULL,
  PRIMARY KEY  (radacctid),
  UNIQUE KEY acctuniqueid (acctuniqueid),
  KEY username (username),
  KEY framedipaddress (framedipaddress),
  KEY acctsessionid (acctsessionid),
  KEY acctsessiontime (acctsessiontime),
  KEY acctstarttime (acctstarttime),
  KEY acctinterval (acctinterval),
  KEY acctstoptime (acctstoptime),
  KEY nasipaddress (nasipaddress)
);

-- T07: radpostauth enhanced with NAS traceability and integrity hash (ISO 27001 A.8.15, A.5.33)
-- authdate is DATETIME(6) with no ON UPDATE — immutable after insert
CREATE TABLE IF NOT EXISTS radpostauth (
  id int(11) NOT NULL auto_increment,
  username varchar(64) NOT NULL default '',
  pass varchar(64) NOT NULL default '',
  reply varchar(32) NOT NULL default '',
  authdate DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  nas_ip_address varchar(15) NOT NULL DEFAULT '',
  nas_identifier varchar(64) NULL,
  nas_port INT NULL,
  calling_station_id varchar(50) NULL,
  called_station_id varchar(50) NULL,
  reply_message TEXT NULL,
  event_source varchar(32) NOT NULL DEFAULT 'radius',
  integrity_hash varchar(71) NULL,
  -- FreeRADIUS node (NODE_NAME) that logged the attempt; not part of integrity_hash
  node_name varchar(64) NULL,
  PRIMARY KEY  (id),
  KEY idx_nas_ip (nas_ip_address),
  KEY idx_calling_station (calling_station_id)
);

-- Custom Audit Table for the Web Admin Application
CREATE TABLE IF NOT EXISTS app_audit_log (
    id INT AUTO_INCREMENT PRIMARY KEY,
    admin_user VARCHAR(255) NOT NULL,
    target_user VARCHAR(255),
    action VARCHAR(50) NOT NULL, -- CREATE, UPDATE, DELETE, AUTH-001..ADMIN-009
    table_affected VARCHAR(50) NOT NULL,
    old_value TEXT,
    new_value TEXT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- T03: admin_users with role column for RBAC (ISO 27001 A.5.15, A.5.18)
CREATE TABLE IF NOT EXISTS admin_users (
    id INT AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    email VARCHAR(255) NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'admin',
    hashed_password VARCHAR(255) NOT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    force_password_change TINYINT(1) NOT NULL DEFAULT 1,
    UNIQUE KEY idx_username (username)
);

-- T04: login_attempts for account lockout (ISO 27001 A.5.17)
CREATE TABLE IF NOT EXISTS login_attempts (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    username        VARCHAR(64) NOT NULL,
    ip_address      VARCHAR(45) NULL,
    attempted_at    DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    success         TINYINT(1)  NOT NULL DEFAULT 0,
    INDEX idx_username_time (username, attempted_at)
) ENGINE=InnoDB;

-- password_setup_links: one-time self-service password setup URLs (#101 part C).
-- Only the SHA-256 of the token is stored. Valid while used_at/revoked_at are
-- NULL and expires_at is in the future (72h).
CREATE TABLE IF NOT EXISTS password_setup_links (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    radcheck_id     INT          NOT NULL,
    username        VARCHAR(64)  NOT NULL,
    password_type   VARCHAR(64)  NOT NULL,
    token_hash      VARCHAR(64)  NOT NULL,
    created_by      VARCHAR(255) NOT NULL,
    created_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6),
    expires_at      DATETIME(6)  NOT NULL,
    used_at         DATETIME(6)  NULL,
    revoked_at      DATETIME(6)  NULL,
    UNIQUE KEY uq_password_setup_links_token_hash (token_hash),
    INDEX ix_password_setup_links_radcheck_id (radcheck_id)
) ENGINE=InnoDB;

-- T05: radius_reply_audit — extended audit table (ISO 27001 A.5.15, A.8.2, A.5.18)
CREATE TABLE IF NOT EXISTS radius_reply_audit (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    username        VARCHAR(64)  NOT NULL,
    nas_ip          VARCHAR(15)  NULL,
    nas_identifier  VARCHAR(64)  NULL,
    radius_group    VARCHAR(64)  NULL,
    reply_attributes JSON        NULL,
    privilege_level VARCHAR(32)  NULL,
    event_type      VARCHAR(32)  NULL,
    created_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6),
    admin_user      VARCHAR(255) NULL,
    old_value       TEXT         NULL,
    new_value       TEXT         NULL,
    record_hash     VARCHAR(71)  NULL,
    INDEX idx_rra_username (username),
    INDEX idx_rra_nas_ip (nas_ip),
    INDEX idx_rra_created_at (created_at)
) ENGINE=InnoDB;

-- T06: access_policy_assignments — NAS-based access control (ISO 27001 A.5.15, A.8.2)
-- nas-categories: nas_ip extended to VARCHAR(50) and made nullable;
--   nas_category_id added for category-based entries (either nas_ip OR nas_category_id required).
CREATE TABLE IF NOT EXISTS access_policy_assignments (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    username        VARCHAR(64)  NOT NULL,
    target_key      VARCHAR(128) NOT NULL,
    nas_ip          VARCHAR(50)  NULL,                  -- NULL when using category-based mapping
    calling_station_id VARCHAR(50) NULL,
    nas_category_id INT          NULL DEFAULT NULL,     -- NULL when using IP-based mapping
    segment_id      INT          NULL DEFAULT NULL,
    cir_id          INT          NULL DEFAULT NULL,     -- CIR-based targeting
    segment_target_key VARCHAR(128) NOT NULL DEFAULT '',
    target_start_ip VARCHAR(50)  NULL,
    target_end_ip   VARCHAR(50)  NULL,
    nas_identifier  VARCHAR(64)  NULL,
    nas_vendor      VARCHAR(64)  NULL,
    radius_group    VARCHAR(64)  NOT NULL,
    privilege_level VARCHAR(32)  NULL,
    justification   TEXT         NULL,
    approved_by     VARCHAR(255) NULL,
    review_date     DATETIME     NULL,
    is_active       TINYINT(1)   NOT NULL DEFAULT 1,
    created_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6),
    updated_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_unpm_target_key (target_key),
    INDEX idx_unpm_nas_ip     (nas_ip),
    INDEX idx_unpm_calling_station_id (calling_station_id),
    INDEX idx_unpm_category   (nas_category_id),
    INDEX idx_unpm_cir       (cir_id),
    INDEX idx_unpm_is_active  (is_active),
    INDEX idx_unpm_review_date (review_date)
) ENGINE=InnoDB;

-- T09: nas_categories — structured device categorization (nas-categories feature)
CREATE TABLE IF NOT EXISTS nas_categories (
    id          INT AUTO_INCREMENT PRIMARY KEY,
    name        VARCHAR(64)  NOT NULL UNIQUE,
    description VARCHAR(200) NULL,
    criticality ENUM('critical','standard','restricted') NOT NULL DEFAULT 'standard',
    vendor      VARCHAR(64)  NULL,
    created_at  DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6),
    INDEX idx_nc_name (name),
    INDEX idx_nc_criticality (criticality)
) ENGINE=InnoDB;

-- T10: device_registry — known endpoint devices (SMs, CPEs) by MAC with category
-- Enables RADIUS Step 1.5: MAC → device category → user category policy.
CREATE TABLE IF NOT EXISTS device_registry (
    id              INT AUTO_INCREMENT PRIMARY KEY,
    mac             VARCHAR(50)  NOT NULL,
    name            VARCHAR(120) NULL DEFAULT NULL,
    category_id     INT          NULL DEFAULT NULL,
    nas_ip          VARCHAR(50)  NULL DEFAULT NULL,
    description     VARCHAR(200) NULL DEFAULT NULL,
    is_active       TINYINT(1)   NOT NULL DEFAULT 1,
    created_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6),
    updated_at      DATETIME(6)  DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    UNIQUE KEY uq_device_mac (mac),
    INDEX idx_device_category (category_id),
    INDEX idx_device_nas_ip   (nas_ip),
    INDEX idx_device_active   (is_active)
) ENGINE=InnoDB;

ALTER TABLE device_registry ADD CONSTRAINT fk_device_category
    FOREIGN KEY (category_id) REFERENCES nas_categories(id) ON DELETE SET NULL;

-- syslog-compliance: Phase 2 - syslog_events table with partitioning by month
-- Partitioning strategy: PARTITION BY RANGE (YEAR(received_at) * 100 + MONTH(received_at))
-- Hash chain fields: previous_hash, hash (SHA256)
CREATE TABLE IF NOT EXISTS syslog_events (
    id BIGINT AUTO_INCREMENT,
    received_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    device_ip VARCHAR(45) NOT NULL,
    facility INT NULL,
    severity INT NULL,
    program VARCHAR(64) NULL,
    message TEXT NOT NULL,
    previous_hash VARCHAR(64) NULL,
    hash VARCHAR(64) NULL,
    PRIMARY KEY (id, received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
PARTITION BY RANGE (YEAR(received_at) * 100 + MONTH(received_at)) (
    PARTITION p202604 VALUES LESS THAN (202605),
    PARTITION p202605 VALUES LESS THAN (202606),
    PARTITION p202606 VALUES LESS THAN (202607),
    PARTITION p202607 VALUES LESS THAN (202608),
    PARTITION p202608 VALUES LESS THAN (202609),
    PARTITION p202609 VALUES LESS THAN (202610),
    PARTITION p202610 VALUES LESS THAN (202611),
    PARTITION p202611 VALUES LESS THAN (202612),
    PARTITION p202612 VALUES LESS THAN (202701),
    PARTITION pmax VALUES LESS THAN MAXVALUE
);

-- Indexes for syslog_events
-- received_id: list keyset pagination; device_received: MAX(received_at) per
-- device (nas-status); hash_pending: hash-chain worker finds hash IS NULL rows.
CREATE INDEX idx_syslog_received_id ON syslog_events(received_at, id);
CREATE INDEX idx_syslog_device_received ON syslog_events(device_ip, received_at);
CREATE INDEX idx_syslog_hash_pending ON syslog_events(hash(1));

-- HA node heartbeat (#158): one row per node, written by the primary's
-- heartbeat replay and read by GET /nodes.
CREATE TABLE IF NOT EXISTS node_heartbeats (
    node_name VARCHAR(64) NOT NULL PRIMARY KEY,
    node_role VARCHAR(16) NOT NULL,
    sent_at DATETIME(6) NOT NULL,           -- node clock, UTC
    received_at DATETIME(6) NOT NULL,       -- primary clock when written, UTC
    first_seen_at DATETIME(6) NOT NULL,
    replication_lag_seconds INT NULL,       -- NULL on the primary or unknown
    queue_backlog INT NULL,                 -- records waiting in the node's detail queues
    status_server VARCHAR(16) NOT NULL,     -- ok | failed | disabled
    app_version VARCHAR(32) NULL,           -- node image version X.Y.Z (#249)
    update_order_id INT NULL,               -- update agent report (#252): order id
    update_state VARCHAR(16) NULL,          -- claim | succeeded | rolled_back | failed
    backup_report VARCHAR(128) NULL,        -- backups of the node (#335), see app/services/node_backup.py
    dictionary_report VARCHAR(32) NULL      -- dictionaries in use (#378): <fingerprint>:<ok|kept|failed>
) ENGINE=InnoDB;

-- Dictionaries changed in the panel (#378). A row wins over the file of the
-- release with the same name; content NULL removes it.
CREATE TABLE IF NOT EXISTS radius_dictionaries (
    filename VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL PRIMARY KEY,
    content MEDIUMTEXT CHARACTER SET utf8mb4 NULL,
    updated_at DATETIME(6) NOT NULL         -- UTC
) ENGINE=InnoDB;

-- The primary's backend rewrites row 1 every 10 s; replication carries it to
-- the replicas, which compute their lag from it.
CREATE TABLE IF NOT EXISTS ha_beacon (
    id TINYINT NOT NULL PRIMARY KEY,        -- always 1
    beat_at DATETIME(6) NOT NULL            -- primary clock, UTC
) ENGINE=InnoDB;

-- Encrypted copies of the server files (#335): what a database backup does not
-- hold (.env, certificates, configuration history). Only the recovery key, which
-- is never stored, opens them. Written by scripts/backup/zr-backup.sh.
CREATE TABLE IF NOT EXISTS server_file_keys (
    id INT AUTO_INCREMENT PRIMARY KEY,      -- the newest one is in use
    certificate TEXT NOT NULL,              -- public half, base64 DER on one line
    fingerprint VARCHAR(16) NOT NULL,
    created_at DATETIME(6) NOT NULL,        -- UTC
    created_by VARCHAR(64) NOT NULL
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS server_file_copies (
    id INT AUTO_INCREMENT PRIMARY KEY,
    key_id INT NOT NULL,
    created_at DATETIME(6) NOT NULL,        -- UTC
    node_name VARCHAR(64) NOT NULL,
    size_bytes BIGINT NOT NULL,
    sha256 VARCHAR(64) NOT NULL,            -- of the encrypted copy
    CONSTRAINT fk_server_file_copies_key FOREIGN KEY (key_id) REFERENCES server_file_keys(id)
) ENGINE=InnoDB;
CREATE TABLE IF NOT EXISTS server_file_chunks (
    copy_id INT NOT NULL,
    seq INT NOT NULL,
    data MEDIUMBLOB NOT NULL,
    PRIMARY KEY (copy_id, seq),
    CONSTRAINT fk_server_file_chunks_copy FOREIGN KEY (copy_id) REFERENCES server_file_copies(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Global notifications (#197): created by the primary's backend; acknowledging
-- marks one read for every admin.
CREATE TABLE IF NOT EXISTS notifications (
    id INT AUTO_INCREMENT PRIMARY KEY,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),  -- UTC
    level VARCHAR(16) NOT NULL,             -- info | warning | error
    source VARCHAR(32) NOT NULL,            -- backup
    title VARCHAR(255) NOT NULL,
    message TEXT NOT NULL,
    dedup_key VARCHAR(191) NOT NULL UNIQUE, -- event that produced it
    acked_at DATETIME(6) NULL,
    acked_by VARCHAR(50) NULL,
    INDEX idx_notifications_acked_at (acked_at)
) ENGINE=InnoDB;

-- Device restarts (#362), detected on syslog ingestion. nas_id is NULL for an
-- unregistered address, whose nas_name is the address, or a deleted NAS.
CREATE TABLE IF NOT EXISTS device_restarts (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nas_id INT NULL,
    nas_name VARCHAR(128) NOT NULL,
    nas_ip VARCHAR(45) NOT NULL,
    restarted_at DATETIME(6) NOT NULL,      -- UTC
    type VARCHAR(16) NOT NULL,              -- command | cold_start
    username VARCHAR(128) NULL,
    message TEXT NOT NULL,                  -- the syslog message that set the type
    INDEX idx_device_restarts_restarted_at (restarted_at),
    CONSTRAINT fk_device_restarts_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- Staged CD (#251): replica update orders authorized by a superadmin. The
-- primary writes pending / cancelled; the replica's update agent (#252) the
-- rest. expires_at is on the primary clock (UTC).
CREATE TABLE IF NOT EXISTS update_orders (
    id INT AUTO_INCREMENT PRIMARY KEY,
    node_name VARCHAR(64) NOT NULL,
    version VARCHAR(32) NOT NULL,
    tag VARCHAR(64) NOT NULL,
    commit_sha VARCHAR(40) NOT NULL,
    authorized_by VARCHAR(50) NOT NULL,
    authorized_at DATETIME(6) NOT NULL,     -- primary clock, UTC
    expires_at DATETIME(6) NOT NULL,        -- primary clock, UTC
    state VARCHAR(16) NOT NULL,             -- pending | running | succeeded | rolled_back | failed | cancelled
    updated_at DATETIME(6) NOT NULL,
    INDEX idx_update_orders_node_name (node_name)
) ENGINE=InnoDB;

-- One row per successful deploy of the primary (scripts/deploy/deploy.sh).
CREATE TABLE IF NOT EXISTS deployments (
    id INT AUTO_INCREMENT PRIMARY KEY,
    node_name VARCHAR(64) NOT NULL,
    version VARCHAR(32) NOT NULL,
    tag VARCHAR(64) NOT NULL,
    commit_sha VARCHAR(40) NOT NULL,
    deployed_at DATETIME(6) NOT NULL,       -- UTC
    result VARCHAR(16) NOT NULL,            -- deployed
    replica_incompatible VARCHAR(255) NULL, -- CHANGELOG marker reason (#253)
    INDEX idx_deployments_version (version)
) ENGINE=InnoDB;

-- Row 1: how long the primary has been green on its version (soak clock).
CREATE TABLE IF NOT EXISTS primary_health (
    id INT NOT NULL PRIMARY KEY,            -- always 1
    version VARCHAR(32) NULL,
    healthy_since DATETIME(6) NULL,         -- UTC; NULL while not green
    updated_at DATETIME(6) NOT NULL
) ENGINE=InnoDB;

-- Optional modules (#264): one row per module a superadmin has toggled. A
-- missing row means disabled, so every module is off after an upgrade.
CREATE TABLE IF NOT EXISTS modules (
    `key` VARCHAR(64) NOT NULL PRIMARY KEY, -- config_backup | credential_rotation | ...
    enabled TINYINT(1) NOT NULL DEFAULT 0,
    updated_at DATETIME(6) NOT NULL,        -- UTC
    updated_by VARCHAR(50) NOT NULL
) ENGINE=InnoDB;

-- Device access module (#265): credential profiles. Username, password and
-- enable secret are Fernet tokens; the key is ZR_VAULT_KEY, never stored here.
CREATE TABLE IF NOT EXISTS credential_profiles (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE,
    description VARCHAR(255) NULL,
    username_enc TEXT NOT NULL,
    password_enc TEXT NOT NULL,
    enable_secret_enc TEXT NULL,
    source VARCHAR(16) NOT NULL DEFAULT 'vault',  -- vault | radius: password read from radcheck (#303)
    updated_at DATETIME(6) NOT NULL,        -- UTC
    updated_by VARCHAR(50) NOT NULL
) ENGINE=InnoDB;

-- Device access module (#265): how each NAS is managed, one-to-one with nas.
CREATE TABLE IF NOT EXISTS nas_management (
    nas_id INT NOT NULL PRIMARY KEY,
    vendor VARCHAR(32) NOT NULL,
    model VARCHAR(32) NOT NULL,             -- Oxidized model
    mgmt_ip VARCHAR(45) NULL,               -- NULL: address in nas.nasname
    protocol VARCHAR(8) NOT NULL DEFAULT 'ssh',  -- ssh | telnet | https
    port INT NULL,                          -- NULL: protocol default
    credential_profile_id INT NULL,
    backup_enabled TINYINT(1) NOT NULL DEFAULT 0,
    updated_at DATETIME(6) NOT NULL,        -- UTC
    updated_by VARCHAR(50) NOT NULL,
    INDEX idx_nas_management_profile (credential_profile_id),
    CONSTRAINT fk_nas_management_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE,
    CONSTRAINT fk_nas_management_profile FOREIGN KEY (credential_profile_id)
        REFERENCES credential_profiles(id) ON DELETE RESTRICT
) ENGINE=InnoDB;

-- SSH host keys (#389): the accepted key of each NAS and, after a change, the
-- offered one that an administrator has not accepted yet.
CREATE TABLE IF NOT EXISTS nas_ssh_host_keys (
    nas_id INT NOT NULL PRIMARY KEY,
    address VARCHAR(255) NOT NULL,          -- host:port where the accepted key was last seen
    key_type VARCHAR(64) NOT NULL,
    public_key TEXT NOT NULL,               -- base64 of the key blob, not a secret
    fingerprint VARCHAR(64) NOT NULL,       -- SHA256:...
    accepted_at DATETIME(6) NOT NULL,       -- UTC
    accepted_by VARCHAR(50) NOT NULL,       -- 'automatic' for the first key
    pending_type VARCHAR(64) NULL,
    pending_public_key TEXT NULL,
    pending_fingerprint VARCHAR(64) NULL,
    pending_seen_at DATETIME(6) NULL,       -- UTC
    CONSTRAINT fk_nas_ssh_host_keys_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Config backup module (#266): last Oxidized run per NAS (exec hook).
CREATE TABLE IF NOT EXISTS nas_backup_status (
    nas_id INT NOT NULL PRIMARY KEY,
    last_status VARCHAR(16) NULL,           -- ok | failed
    last_attempt_at DATETIME(6) NULL,       -- UTC
    last_success_at DATETIME(6) NULL,       -- UTC
    last_error VARCHAR(255) NULL,
    previous_success_at DATETIME(6) NULL,   -- UTC, the success before last_success_at (#272)
    failing_since DATETIME(6) NULL,        -- UTC, first failure since the last success (#269)
    last_commit VARCHAR(64) NULL,
    last_commit_at DATETIME(6) NULL,        -- UTC (#342)
    acked_commit VARCHAR(64) NULL,          -- last commit acknowledged or read
    acked_by VARCHAR(50) NULL,
    acked_at DATETIME(6) NULL,              -- UTC
    CONSTRAINT fk_nas_backup_status_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Change control (#272): records are cancelled, never edited or deleted.
CREATE TABLE IF NOT EXISTS change_records (
    id INT AUTO_INCREMENT PRIMARY KEY,
    type VARCHAR(16) NOT NULL,              -- standard | normal | emergency
    reason VARCHAR(500) NOT NULL,
    ticket VARCHAR(64) NULL,
    window_start DATETIME(6) NOT NULL,      -- UTC
    window_end DATETIME(6) NOT NULL,        -- UTC
    created_by VARCHAR(50) NOT NULL,
    created_at DATETIME(6) NOT NULL,        -- UTC
    cancelled_by VARCHAR(50) NULL,
    cancelled_at DATETIME(6) NULL           -- UTC
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS change_record_nas (
    id INT AUTO_INCREMENT PRIMARY KEY,
    change_id INT NOT NULL,
    nas_id INT NULL,                        -- NULL once the NAS is deleted
    nas_name VARCHAR(128) NOT NULL,
    UNIQUE KEY uq_change_record_nas (change_id, nas_id),
    INDEX ix_change_record_nas_nas_id (nas_id),
    CONSTRAINT fk_change_record_nas_change FOREIGN KEY (change_id) REFERENCES change_records(id) ON DELETE CASCADE,
    CONSTRAINT fk_change_record_nas_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- Version a NAS of a change record had before or after the change (#357).
CREATE TABLE IF NOT EXISTS change_checkpoints (
    id INT AUTO_INCREMENT PRIMARY KEY,
    change_nas_id INT NOT NULL,
    phase VARCHAR(8) NOT NULL,              -- before | after
    state VARCHAR(8) NOT NULL,              -- pending | ok | failed
    requested_by VARCHAR(50) NOT NULL,
    requested_at DATETIME(6) NOT NULL,      -- UTC
    finished_at DATETIME(6) NULL,           -- UTC
    `commit` VARCHAR(64) NULL,
    error VARCHAR(255) NULL,
    run VARCHAR(32) NULL,                   -- duration of the Oxidized run
    UNIQUE KEY uq_change_checkpoints_nas_phase (change_nas_id, phase),
    CONSTRAINT fk_change_checkpoints_nas FOREIGN KEY (change_nas_id) REFERENCES change_record_nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Configuration as the device exported it, encrypted with ZR_VAULT_KEY (#370).
CREATE TABLE IF NOT EXISTS config_originals (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nas_id INT NOT NULL,
    content_enc MEDIUMTEXT NOT NULL,
    size_bytes INT NOT NULL,                -- of the file, not of the encrypted text
    stored_at DATETIME(6) NOT NULL,         -- UTC, first backup with this version
    last_seen_at DATETIME(6) NOT NULL,      -- UTC, last backup with this version
    INDEX idx_config_originals_nas (nas_id, id),
    CONSTRAINT fk_config_originals_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- One configuration change stored by Oxidized (#272); change_id NULL: unregistered.
CREATE TABLE IF NOT EXISTS config_commits (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nas_id INT NULL,                        -- NULL once the NAS is deleted
    nas_name VARCHAR(128) NOT NULL,
    `commit` VARCHAR(64) NOT NULL,
    committed_at DATETIME(6) NOT NULL,      -- UTC
    first_change_at DATETIME(6) NOT NULL,   -- UTC
    last_change_at DATETIME(6) NOT NULL,    -- UTC
    time_source VARCHAR(16) NOT NULL,       -- syslog | interval
    change_id INT NULL,
    linked_by VARCHAR(50) NULL,             -- NULL: linked by the reconciliation
    authors TEXT NULL,                      -- JSON (#359); NULL: stored before it was recorded
    UNIQUE KEY uq_config_commits_nas_commit (nas_id, `commit`),
    INDEX idx_config_commits_committed_at (committed_at),
    INDEX ix_config_commits_change_id (change_id),
    CONSTRAINT fk_config_commits_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE SET NULL,
    CONSTRAINT fk_config_commits_change FOREIGN KEY (change_id) REFERENCES change_records(id) ON DELETE SET NULL
) ENGINE=InnoDB;

-- Compliance (#273): lines the configuration of the NAS of a category must have or not.
CREATE TABLE IF NOT EXISTS compliance_rules (
    id INT AUTO_INCREMENT PRIMARY KEY,
    category_id INT NOT NULL,
    model VARCHAR(32) NULL,                 -- NULL: every NAS of the category
    name VARCHAR(128) NOT NULL,
    expect VARCHAR(16) NOT NULL,            -- present | absent
    `match` VARCHAR(16) NOT NULL,           -- line | pattern
    text VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    updated_by VARCHAR(50) NOT NULL,
    updated_at DATETIME(6) NOT NULL,        -- UTC
    INDEX ix_compliance_rules_category_id (category_id),
    CONSTRAINT fk_compliance_rules_category FOREIGN KEY (category_id) REFERENCES nas_categories(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS compliance_results (
    nas_id INT NOT NULL PRIMARY KEY,
    `commit` VARCHAR(64) NOT NULL,
    rules_hash VARCHAR(64) NOT NULL,
    checked_at DATETIME(6) NOT NULL,        -- UTC
    notified BOOLEAN NOT NULL,
    CONSTRAINT fk_compliance_results_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS compliance_violations (
    nas_id INT NOT NULL,
    rule_id INT NOT NULL,
    line VARCHAR(255) NULL,                 -- the forbidden line; NULL: a required line is missing
    since DATETIME(6) NOT NULL,             -- UTC
    PRIMARY KEY (nas_id, rule_id),
    INDEX ix_compliance_violations_rule_id (rule_id),
    CONSTRAINT fk_compliance_violations_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE,
    CONSTRAINT fk_compliance_violations_rule FOREIGN KEY (rule_id) REFERENCES compliance_rules(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS compliance_exceptions (
    nas_id INT NOT NULL,
    rule_id INT NOT NULL,
    reason VARCHAR(500) NOT NULL,
    expires_at DATETIME(6) NOT NULL,        -- UTC
    created_by VARCHAR(50) NOT NULL,
    created_at DATETIME(6) NOT NULL,        -- UTC
    PRIMARY KEY (nas_id, rule_id),
    INDEX ix_compliance_exceptions_rule_id (rule_id),
    CONSTRAINT fk_compliance_exceptions_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE,
    CONSTRAINT fk_compliance_exceptions_rule FOREIGN KEY (rule_id) REFERENCES compliance_rules(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS compliance_daily (
    day DATE NOT NULL PRIMARY KEY,          -- UTC
    compliant INT NOT NULL,
    drift INT NOT NULL,
    unknown INT NOT NULL
) ENGINE=InnoDB;

-- Automation engine (#274): one row per Ansible run; no credentials, output masked.
CREATE TABLE IF NOT EXISTS automation_runs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    run_uuid VARCHAR(36) NOT NULL,
    playbook VARCHAR(64) NOT NULL,
    purpose VARCHAR(200) NOT NULL,
    requested_by VARCHAR(50) NOT NULL,
    state VARCHAR(16) NOT NULL,             -- pending | running | successful | failed | timeout | error
    target_nas_ids JSON NOT NULL,
    host_results JSON NULL,
    output MEDIUMTEXT NULL,                 -- secrets masked
    error VARCHAR(255) NULL,
    created_at DATETIME(6) NOT NULL,        -- UTC
    started_at DATETIME(6) NULL,            -- UTC
    finished_at DATETIME(6) NULL,           -- UTC
    UNIQUE KEY uq_automation_runs_uuid (run_uuid),
    INDEX idx_automation_runs_state (state)
) ENGINE=InnoDB;

-- Credential rotation (#270): local emergency account of each NAS (vault-encrypted, never listed).
CREATE TABLE IF NOT EXISTS nas_local_accounts (
    nas_id INT NOT NULL PRIMARY KEY,
    username_enc VARCHAR(512) NULL,
    password_enc VARCHAR(512) NULL,
    retiring_username_enc VARCHAR(512) NULL,
    pending_username_enc VARCHAR(512) NULL,
    pending_password_enc VARCHAR(512) NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'none',   -- none | active | rotating | cleanup_pending | failed
    generation INT NOT NULL DEFAULT 0,
    last_rotated_at DATETIME(6) NULL,            -- UTC
    first_revealed_at DATETIME(6) NULL,          -- UTC
    rotate_due_at DATETIME(6) NULL,              -- UTC
    last_error VARCHAR(255) NULL,
    created_at DATETIME(6) NOT NULL,             -- UTC
    updated_at DATETIME(6) NOT NULL,             -- UTC
    INDEX idx_nas_local_accounts_due (rotate_due_at),
    CONSTRAINT fk_nas_local_accounts_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Credential rotation (#270): dry runs and rotations of several NAS; results never hold a password.
CREATE TABLE IF NOT EXISTS credential_rotation_jobs (
    id INT AUTO_INCREMENT PRIMARY KEY,
    kind VARCHAR(10) NOT NULL,                   -- dry_run | rotate | auto
    scope VARCHAR(10) NOT NULL,                  -- all | category | nas
    target VARCHAR(16) NOT NULL DEFAULT 'local_account',  -- local_account | radius_secret
    category_id INT NULL,
    nas_ids JSON NOT NULL,
    rate_seconds INT NOT NULL DEFAULT 30,
    state VARCHAR(10) NOT NULL,                  -- pending | running | done | failed
    results JSON NULL,
    requested_by VARCHAR(50) NOT NULL,
    dry_run_job_id INT NULL UNIQUE,               -- one rotate job per dry run
    error VARCHAR(255) NULL,
    created_at DATETIME(6) NOT NULL,             -- UTC
    started_at DATETIME(6) NULL,                 -- UTC
    finished_at DATETIME(6) NULL,                -- UTC
    INDEX idx_credential_rotation_jobs_state (state)
) ENGINE=InnoDB;

-- RADIUS shared secret rotation (#271): one row per NAS; secrets are encrypted and never returned.
CREATE TABLE IF NOT EXISTS nas_secret_rotations (
    nas_id INT NOT NULL PRIMARY KEY,
    pending_secret_enc VARCHAR(512) NULL,
    previous_secret_enc VARCHAR(512) NULL,
    state VARCHAR(16) NOT NULL DEFAULT 'none',   -- none | rotating | verifying | done | reverted | manual | failed
    last_rotated_at DATETIME(6) NULL,            -- UTC
    last_error VARCHAR(255) NULL,
    created_at DATETIME(6) NOT NULL,             -- UTC
    updated_at DATETIME(6) NOT NULL,             -- UTC
    CONSTRAINT fk_nas_secret_rotations_nas FOREIGN KEY (nas_id) REFERENCES nas(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- IAM & NAC RBAC tables

CREATE TABLE IF NOT EXISTS network_segments (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL UNIQUE,
    cidr VARCHAR(50) NOT NULL,
    description TEXT NULL,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    INDEX idx_ns_name (name)
) ENGINE=InnoDB;

-- CIR Model: Circuit Identifier Records for CIR-based access resolution
CREATE TABLE IF NOT EXISTS circuits (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL UNIQUE,
    circuit_id VARCHAR(64) NOT NULL,
    carrier VARCHAR(64) NULL,
    type VARCHAR(32) NOT NULL DEFAULT 'ethernet',
    description TEXT NULL,
    is_active TINYINT(1) NOT NULL DEFAULT 1,
    created_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6),
    updated_at DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
    UNIQUE KEY uk_circuit_id (circuit_id),
    INDEX idx_circuit_name (name),
    INDEX idx_circuit_active (is_active)
) ENGINE=InnoDB;

-- Add FK for nas.category_id to nas_categories
ALTER TABLE nas ADD CONSTRAINT fk_nas_category FOREIGN KEY (category_id) REFERENCES nas_categories(id) ON DELETE SET NULL;

-- Add FK for access_policy_assignments.nas_category_id to nas_categories
ALTER TABLE access_policy_assignments ADD CONSTRAINT fk_unpm_category FOREIGN KEY (nas_category_id) REFERENCES nas_categories(id) ON DELETE SET NULL;

-- Add FK for access_policy_assignments.segment_id to network_segments
-- FIX #55: Changed from ON DELETE SET NULL to ON DELETE RESTRICT to enforce:
-- 1. DB-level protection against orphaned privilege-map rows
-- 2. Matches API-level protection (router checks before delete)
-- 3. Consistent behavior regardless of delete path (API vs direct SQL)
ALTER TABLE access_policy_assignments ADD CONSTRAINT fk_unpm_segment FOREIGN KEY (segment_id) REFERENCES network_segments(id) ON DELETE RESTRICT;

-- nas_cidr_ranges VIEW: pre-computes network range boundaries for CIDR-aware policy lookup.
-- Used by the FreeRADIUS nas_based_authorization policy (Step 2: category fallback).
-- LOCATE check handles plain IPs (no slash) by defaulting prefix_len to 32.
CREATE OR REPLACE VIEW nas_cidr_ranges AS
SELECT
    n.id,
    n.nasname,
    n.category_id,
    nc.name        AS category_name,
    nc.criticality AS category_criticality,
    INET_ATON(SUBSTRING_INDEX(n.nasname, '/', 1)) AS net_start,
    INET_ATON(SUBSTRING_INDEX(n.nasname, '/', 1))
        + POW(2, 32 - CAST(
            CASE WHEN LOCATE('/', n.nasname) > 0
                THEN SUBSTRING_INDEX(n.nasname, '/', -1)
                ELSE '32'
            END AS UNSIGNED)) - 1              AS net_end,
    CAST(
        CASE WHEN LOCATE('/', n.nasname) > 0
            THEN SUBSTRING_INDEX(n.nasname, '/', -1)
            ELSE '32'
        END AS UNSIGNED)                       AS prefix_len
FROM nas n
JOIN nas_categories nc ON n.category_id = nc.id;

-- ============================================================================
-- Fix for Linux host networking: ensure radius user can connect via loopback
-- When radius uses network_mode:host, it connects from 127.0.0.1/localhost
-- Also allow connections from Docker bridge network (172.18.0.0/16)
-- ============================================================================
CREATE USER IF NOT EXISTS 'radius'@'127.0.0.1' IDENTIFIED BY 'your-radius-db-password-here';
CREATE USER IF NOT EXISTS 'radius'@'localhost' IDENTIFIED BY 'your-radius-db-password-here';
CREATE USER IF NOT EXISTS 'radius'@'%' IDENTIFIED BY 'your-radius-db-password-here';
GRANT ALL PRIVILEGES ON radius.* TO 'radius'@'127.0.0.1';
GRANT ALL PRIVILEGES ON radius.* TO 'radius'@'localhost';
GRANT ALL PRIVILEGES ON radius.* TO 'radius'@'%';
FLUSH PRIVILEGES;
