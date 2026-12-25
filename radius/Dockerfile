FROM freeradius/freeradius-server:3.2.3

# Install netcat for MySQL health checks (Debian-based image, not Alpine)
RUN apt-get update && apt-get install -y --no-install-recommends netcat-openbsd && rm -rf /var/lib/apt/lists/*

# Enable SQL module by linking
RUN cd /etc/raddb/mods-enabled && \
    ln -s ../mods-available/sql sql

# Configure SQL to use MySQL/MariaDB
# We replace the entire sql config file content with a simplified version that uses env vars

# Configure SQL to use MySQL/MariaDB
# We expect the container to pick up env vars automatically for the standard sql module
# or we will mount a correct config if needed. But for now, let's trust the default module config structure
# which reads env vars.

# SQL module tweaks (radius/sql is bind-mounted over this file at runtime;
# read_clients is off there: NAS clients come from sites/dynamic-clients)
# Also FIX THE DRIVER which defaults to rlm_sql_null
# AND disable TLS ca_file check which fails (we don't use TLS for local docker db)
# AND hardcode connection params because env vars seem flaky in this context
RUN sed -i 's/driver = "rlm_sql_null"/driver = "rlm_sql_mysql"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*client_table = "nas"/client_table = "nas"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/ca_file = "/# ca_file = "/g' /etc/raddb/mods-available/sql && \
    sed -i 's/certificate_file = "/# certificate_file = "/g' /etc/raddb/mods-available/sql && \
    sed -i 's/private_key_file = "/# private_key_file = "/g' /etc/raddb/mods-available/sql && \
    sed -i 's/tls_required = yes/tls_required = no/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*server = .*/server = "$ENV{DB_HOST}"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*port = .*/port = "3306"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*login = .*/login = "radius"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*password = .*/password = "secure_radius_password"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/#\s*radius_db = .*/radius_db = "radius"/g' /etc/raddb/mods-available/sql && \
    sed -i 's/min = .*/min = 1/g' /etc/raddb/mods-available/sql && \
    sed -i 's/spare = .*/spare = 1/g' /etc/raddb/mods-available/sql && \
    sed -i 's/start = .*/start = 1/g' /etc/raddb/mods-available/sql && \
    sed -i 's/idle_timeout = .*/idle_timeout = 0/g' /etc/raddb/mods-available/sql && \
    sed -i 's/authorize_group_reply_query = "SELECT id, groupname, attribute, value, op FROM/authorize_group_reply_query = "SELECT id, groupname, attribute, CAST(value AS CHAR) AS value, op FROM/g' /etc/raddb/mods-available/sql

# Enable linelog module (custom config)
# linelog is referenced in radius/default.conf (bind-mounted), so we just
# need the module available inside the image.
COPY linelog /etc/raddb/mods-available/linelog
RUN cd /etc/raddb/mods-enabled && \
    ln -sf ../mods-available/linelog linelog

# Custom dictionaries (panel and release files) are prepared at runtime by dictionaries.pl.
# No hardcoded includes — all vendor dictionaries are removed below.

# COMPLETELY REMOVE all vendor dictionary files from the image
# This ensures they're not available for grep queries in the backend
RUN cd /usr/share/freeradius && \
    rm -f dictionary.cisco* dictionary.mikrotik dictionary.ruckus \
           dictionary.motorola* dictionary.cambium dictionary.aruba dictionary.cablelabs \
           dictionary.wimax dictionary.chillispot dictionary.usr* dictionary.alcatel* \
           dictionary.alteon dictionary.altiga dictionary.bay dictionary.bigswitch \
           dictionary.bintec dictionary.bluecoat dictionary.boingo dictionary.bristol \
           dictionary.broadsoft dictionary.brocade dictionary.bskyb dictionary.bt \
           dictionary.colubris dictionary.cosine dictionary.dellemc dictionary.digium \
           dictionary.dlink dictionary.dragonwave dictionary.epygi dictionary.equallogic \
           dictionary.ericsson* dictionary.extreme dictionary.f5 dictionary.fortinet \
           dictionary.foundry dictionary.gandalf dictionary.gemtek dictionary.h3c \
           dictionary.hillstone dictionary.hp dictionary.huawei dictionary.iea \
           dictionary.juniper dictionary.karlnet dictionary.lancom dictionary.lucent \
           dictionary.meraki dictionary.mellanox dictionary.mimosa dictionary.navini \
           dictionary.netscreen dictionary.nokia dictionary.nortel dictionary.paloalto \
           dictionary.perle dictionary.pfsense dictionary.pica8 dictionary.proxim \
           dictionary.quiconnect dictionary.rcntec dictionary.riverbed dictionary.roaringpenguin \
           dictionary.ruggedcom dictionary.sangoma dictionary.siemens dictionary.sonicwall \
           dictionary.starent dictionary.symbol dictionary.telebit dictionary.telrad \
           dictionary.trapeze dictionary.trippline dictionary.tropos dictionary.unix \
           dictionary.utstarcom dictionary.verizon dictionary.wichorus dictionary.wifialliance \
           dictionary.xedia dictionary.xylan dictionary.yubico dictionary.zte dictionary.zyxel \
           dictionary.3com dictionary.3gpp* dictionary.acc dictionary.adtran dictionary.adva \
           dictionary.aerohive dictionary.airespace dictionary.aptilo dictionary.arista \
           dictionary.audiocodes dictionary.avaya dictionary.azaire dictionary.citrix \
           dictionary.clavister dictionary.cnergee dictionary.columbia_university \
           dictionary.compatible dictionary.covaro dictionary.dante dictionary.efficientip \
           dictionary.eleven dictionary.eltex dictionary.erx dictionary.freeswitch \
           dictionary.garderos dictionary.infoblox dictionary.ipunplugged dictionary.itk \
           dictionary.kineto dictionary.lantronix dictionary.livingston dictionary.localweb \
           dictionary.manzara dictionary.meinberg dictionary.merit dictionary.meru \
           dictionary.microsemi dictionary.net dictionary.netelastic dictionary.networkphysics \
           dictionary.nexans dictionary.nile dictionary.nomadix dictionary.ntua \
           dictionary.packeteer dictionary.patton dictionary.propel dictionary.prosoft \
           dictionary.purewave dictionary.quintum dictionary.redcreek dictionary.sg \
           dictionary.shasta dictionary.shiva dictionary.slipstream dictionary.sofaware \
           dictionary.softbank dictionary.springtide dictionary.surfnet dictionary.t_systems_nova \
           dictionary.telkom dictionary.travelping dictionary.ukerna dictionary.valemount \
           dictionary.vasexperts dictionary.versanet dictionary.walabi dictionary.waverider \
           dictionary.zeus dictionary.usr.illegal dictionary.ascend.illegal \
           dictionary.alvarion.wimax.v2_2 dictionary.nokia.conflict dictionary.openser \
           dictionary.starent.vsa1 dictionary.wimax.wichorus dictionary.cisco.vpn3000 2>/dev/null || true

# Comment out remaining vendor includes in main dictionary (should be empty anyway after rm)
RUN cd /usr/share/freeradius && \
    sed -i '/^\$INCLUDE dictionary\./{s/^/#/}' dictionary && \
    sed -i 's/^#\$INCLUDE dictionary\.rfc/$INCLUDE dictionary.rfc/' dictionary && \
    sed -i 's/^#\$INCLUDE dictionary\.iana/$INCLUDE dictionary.iana/' dictionary && \
    sed -i 's/^#\$INCLUDE dictionary\.freeradius\.internal/$INCLUDE dictionary.freeradius.internal/' dictionary && \
    sed -i 's/^#\$INCLUDE dictionary\.compat/$INCLUDE dictionary.compat/' dictionary && \
    sed -i 's/dictionary\.compatible/dictionary.compat/' dictionary && \
    sed -i 's/^#\$INCLUDE dictionary\.microsoft/$INCLUDE dictionary.microsoft/' dictionary && \
    # FreeRADIUS vendor (11344): Status-Server statistics attributes (#153).
    # Without it a statistics request crashes the server ("No memory!").
    sed -i 's/^#\$INCLUDE dictionary\.freeradius$/$INCLUDE dictionary.freeradius/' dictionary

# Enable EAP-TTLS
# CRITICAL: For EAP-TTLS to return SQL attributes (like Cambium-Canopy-UserLevel),
# we MUST enable use_tunneled_reply = yes.
RUN sed -i 's/use_tunneled_reply = no/use_tunneled_reply = yes/g' /etc/raddb/mods-available/eap

# Note: default_eap_type for TTLS should NOT be changed here
# The inner authentication method (PAP vs MD5) is configured inside the TTLS section
# Keep as md5 - this is the outer EAP type default, not the inner TTLS method
# (Default is md5, so no sed needed)

# ============================================================================
# TLS Fix for Cambium PMP 450i - EAP-TTLS with TLS 1.0
# ============================================================================
# Problem: Cambium PMP 450i sends TLS 1.3 ClientHello but can only negotiate
# TLS 1.0. OpenSSL 3.x blocks TLS 1.0 by default, causing all SMs to fail.
#
# Fix 1/2: Configure FreeRADIUS EAP to accept TLS 1.0+cipher override
RUN sed -i 's/tls_min_version = "1.2"/tls_min_version = "1.0"/g' /etc/raddb/mods-available/eap && \
    sed -i 's/tls_max_version = "1.2"/tls_max_version = "1.2"/g' /etc/raddb/mods-available/eap && \
    sed -i 's/tls_max_version = "1.3"/tls_max_version = "1.2"/g' /etc/raddb/mods-available/eap && \
    sed -i 's/#\s*cipher_list = "DEFAULT"/cipher_list = "DEFAULT:@SECLEVEL=0"/g' /etc/raddb/mods-available/eap && \
    sed -i 's/cipher_list = "DEFAULT"/cipher_list = "DEFAULT:@SECLEVEL=0"/g' /etc/raddb/mods-available/eap && \
    sed -i 's/tls_min_version = "1.2"/tls_min_version = "1.0"/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/tls_max_version = "1.2"/tls_max_version = "1.2"/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/tls_max_version = "1.3"/tls_max_version = "1.2"/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/#\s*cipher_list = "DEFAULT"/cipher_list = "DEFAULT:@SECLEVEL=0"/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/cipher_list = "DEFAULT"/cipher_list = "DEFAULT:@SECLEVEL=0"/g' /etc/raddb/mods-enabled/eap

# Fix 2/2: Enable TLS 1.0 at OpenSSL system level in the container
# OpenSSL 3.x in Debian/Ubuntu blocks TLS 1.0 by default - need to override
# Must REPLACE existing system_default_sect, not add a new one
RUN sed -i '/\[system_default_sect\]/,/^$/s/CipherString = .*/CipherString = DEFAULT:@SECLEVEL=0/' /etc/ssl/openssl.cnf && \
    sed -i '/\[system_default_sect\]/,/^$/s/MinProtocol = .*/MinProtocol = TLSv1/' /etc/ssl/openssl.cnf

# Enable certificate verification (required for production)
# CA file is needed for clients to verify server certificate
RUN sed -i 's/#\s*ca_file = \${cadir}\/ca.pem/ca_file = ${cadir}\/ca.pem/g' /etc/raddb/mods-available/eap && \
    sed -i 's/# ca_file = \${cadir}\/ca.pem/ca_file = ${cadir}\/ca.pem/g' /etc/raddb/mods-available/eap && \
    sed -i 's/^#\s*ca_path = \${cadir}/ca_path = ${cadir}/g' /etc/raddb/mods-available/eap && \
    sed -i 's/^# ca_path = \${cadir}/ca_path = ${cadir}/g' /etc/raddb/mods-available/eap && \
    sed -i 's/#\s*ca_file = \${cadir}\/ca.pem/ca_file = ${cadir}\/ca.pem/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/# ca_file = \${cadir}\/ca.pem/ca_file = ${cadir}\/ca.pem/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/^#\s*ca_path = \${cadir}/ca_path = ${cadir}/g' /etc/raddb/mods-enabled/eap && \
    sed -i 's/^# ca_path = \${cadir}/ca_path = ${cadir}/g' /etc/raddb/mods-enabled/eap

# Fix: explicitly set private_key_file to server.key and certificate_file to server.pem
# FreeRADIUS default has private_key_file = ${certdir}/server.pem which expects the key inside server.pem
# Our setup has the key in server.key (separate file) — must configure this explicitly
RUN sed -i 's|private_key_file = \${certdir}/server.pem|private_key_file = ${certdir}/server.key|g' /etc/raddb/mods-available/eap && \
    sed -i 's|private_key_file = \${certdir}/server.pem|private_key_file = ${certdir}/server.key|g' /etc/raddb/mods-enabled/eap

# Enable group reading in SQL module config
RUN sed -i 's/#\s*read_groups = yes/read_groups = yes/g' /etc/raddb/mods-available/sql

# Enable EAP-TTLS configuration (but default to MD5)
# ...



# Copy custom policies (nas_based_authorization for ISO 27001 A.8.3)
COPY policy.d/nas_based_authorization /etc/raddb/policy.d/nas_based_authorization
# Huntgroup enforcement for radgroupcheck rows (issue #92); invoked from default.conf
COPY policy.d/nas_huntgroup_enforcement /etc/raddb/policy.d/nas_huntgroup_enforcement

# NAS clients looked up in SQL on first packet (no restart on NAS changes)
COPY sites/dynamic-clients /etc/raddb/sites-enabled/dynamic-clients

# Store-and-forward for SQL writes (#152): queue modules, the policy that
# queues post-auth records, and the reader that replays them into SQL
COPY mods/buffer /etc/raddb/mods-enabled/buffer
COPY policy.d/postauth_buffer /etc/raddb/policy.d/postauth_buffer
# Records an empty password apart from a wrong one (#334)
COPY policy.d/empty_password /etc/raddb/policy.d/empty_password
COPY sites/buffered-sql /etc/raddb/sites-enabled/buffered-sql

# Status-Server health checks (#153); the entrypoint removes it when
# RADIUS_STATUS_SECRET is unset
COPY sites/status /etc/raddb/sites-enabled/status
EXPOSE 18121/udp

# Node heartbeat (#158): the sender runs in the background of the entrypoint;
# the virtual servers queue it (mods/buffer) and replay it to the primary
COPY sites/heartbeat /etc/raddb/sites-enabled/heartbeat
COPY heartbeat.sh /usr/local/lib/zr/heartbeat.sh
# Image version reported in the heartbeat (#249); bumped by the release script.
COPY VERSION /usr/local/lib/zr/VERSION
RUN sed -i 's/\r$//' /usr/local/lib/zr/heartbeat.sh && chmod +x /usr/local/lib/zr/heartbeat.sh

# Dictionaries of the node, from its files and its local database (#378)
COPY dictionaries.pl /usr/local/lib/zr/dictionaries.pl
RUN sed -i 's/\r$//' /usr/local/lib/zr/dictionaries.pl && chmod +x /usr/local/lib/zr/dictionaries.pl && \
    perl -MDBI -MDBD::mysql -MDigest::SHA -e 1

# Database topology per node role (#154), sourced by the entrypoint
COPY node-db.sh /usr/local/lib/zr/node-db.sh
RUN sed -i 's/\r$//' /usr/local/lib/zr/node-db.sh

# Copy entrypoint script
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN sed -i 's/\r$//' /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

# No symlink between /etc/freeradius/certs and /etc/raddb/certs.
# They are now two separate directories:
#   * /etc/freeradius/certs is the named volume target (NOT a host bind mount).
#   * /etc/raddb/certs is a container-internal directory owned by freerad.
# The entrypoint generates the seed certs in the named volume and applies
# chown to it — the host working tree is never touched. (Fixes #85.)

RUN chown -R freerad:freerad /etc/raddb
EXPOSE 1812/udp 1813/udp

ENTRYPOINT ["/docker-entrypoint.sh"]
# Foreground, log to stdout, no debug output (issue #102).
# Set RADIUS_DEBUG=yes to run with -X instead (see docker-entrypoint.sh).
CMD ["freeradius", "-f", "-l", "stdout"]
