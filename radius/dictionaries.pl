#!/usr/bin/perl
# Dictionaries of this RADIUS node (#378).
#
# The panel stores what it changes in the table radius_dictionaries, which
# replication carries to every node. The set a node uses is the files of its
# release plus those rows: a row wins over the file with the same name, and a
# row without content removes it.
#
#   dictionaries.pl start   run by docker-entrypoint.sh before FreeRADIUS: builds
#                           the set, checks that FreeRADIUS loads it and writes
#                           the $INCLUDE lines. If the set of the database does
#                           not load, it uses the last one that worked, then the
#                           files of the release.
#   dictionaries.pl watch   in the background: when the set of the local database
#                           changes and loads, it stops FreeRADIUS so that the
#                           container starts again with it. A set that does not
#                           load restarts nothing.
#
# Files in DICT_STATE_DIR (a named volume):
#   active/     the set in use, the last one that worked
#   candidate/  the set being checked
#   report      "<fingerprint>:<ok|kept|failed>", sent in the heartbeat
#   attempted   fingerprint of the last set of the database that was checked
#
# Settings: DICT_SYNC_INTERVAL (seconds, default 30) and DICT_REPLICA_DELAY
# (default 60): the first replica by name waits this long, the second one twice as
# long, and so on, so the nodes do not restart together.

use strict;
use warnings;
use Digest::SHA qw(sha256_hex);
use File::Path qw(remove_tree make_path);

$| = 1;

my $RELEASE = $ENV{DICT_RELEASE_DIR}  || '/etc/raddb/custom_dictionaries';
my $STATE   = $ENV{DICT_STATE_DIR}    || '/var/lib/zr-dictionaries';
my $INCLUDE = $ENV{DICT_INCLUDE_FILE} || '/etc/raddb/dictionary';
my $MARKER  = '# CUSTOM_DICTIONARIES';
my $RETRY   = 600;    # seconds before checking again a set that did not load

my ($ACTIVE, $CANDIDATE) = ("$STATE/active", "$STATE/candidate");

sub setting {
    my ($name, $default, $min) = @_;
    my $value = $ENV{$name};
    return $default unless defined $value && $value ne '';
    return $value if $value =~ /^[0-9]{1,5}$/ && $value >= $min;
    print "dictionaries: $name='$value' is invalid, using $default\n";
    return $default;
}

sub slurp {
    my ($path) = @_;
    open(my $fh, '<:raw', $path) or return undef;
    local $/;
    my $content = <$fh>;
    close $fh;
    return defined $content ? $content : '';
}

sub spew {
    my ($path, $content) = @_;
    open(my $fh, '>:raw', $path) or die "cannot write $path: $!\n";
    print $fh $content;
    close $fh or die "cannot write $path: $!\n";
    chmod 0644, $path;
}

# The name goes into an $INCLUDE line: one word, no path.
sub safe_name {
    my ($name) = @_;
    $name =~ s/[^A-Za-z0-9._-]/_/g;
    $name =~ s/^\./_/;    # read_dir skips hidden files
    return $name;
}

sub read_dir {
    my ($dir) = @_;
    my %set;
    opendir(my $dh, $dir) or return {};
    for my $name (readdir $dh) {
        next if $name =~ /^\./ || !-f "$dir/$name";
        my $content = slurp("$dir/$name");
        $set{ safe_name($name) } = $content if defined $content;
    }
    closedir $dh;
    return \%set;
}

sub write_dir {
    my ($dir, $set) = @_;
    remove_tree($dir);
    make_path($dir, { mode => 0755 });
    spew("$dir/$_", $set->{$_}) for sort keys %$set;
}

# The local database, or undef when it cannot be reached.
sub database {
    require DBI;
    my $dsn = sprintf 'DBI:mysql:database=%s;host=%s;port=%s;mysql_connect_timeout=5',
        $ENV{DB_NAME} || 'radius', $ENV{DB_HOST} || 'db', $ENV{DB_PORT} || 3306;
    my $dbh = DBI->connect($dsn, $ENV{DB_USER}, $ENV{DB_PASS}, { RaiseError => 0, PrintError => 0 });
    $dbh->do('SET NAMES utf8mb4') if $dbh;
    return $dbh;
}

# Rows of the local database, or undef when it cannot be read. A database that
# predates the table has no rows: this node then uses its own files.
sub rows {
    my $dbh = database() or return undef;
    my $rows = $dbh->selectall_arrayref('SELECT filename, content FROM radius_dictionaries');
    my $error = $dbh->err || 0;
    $dbh->disconnect;
    return [] if $error == 1146;    # no such table
    return $error ? undef : $rows;
}

# The set of the database and, as a last resort, the release without the copies
# that the panel keeps there of the uploaded files.
sub database_sets {
    my $rows = rows();
    return () unless $rows;
    my ($set, $shipped) = (read_dir($RELEASE), read_dir($RELEASE));
    # Removals first: two names can become the same one.
    delete $set->{ safe_name($_->[0]) } for grep { !defined $_->[1] } @$rows;
    for my $row (grep { defined $_->[1] } @$rows) {
        my ($name, $content) = (safe_name($row->[0]), $row->[1]);
        $set->{$name} = $content;
        delete $shipped->{$name}
            if defined $shipped->{$name} && unix($shipped->{$name}) eq unix($content);
    }
    return ($set, $shipped);
}

sub unix { my ($text) = @_; $text =~ s/\r\n?/\n/g; return $text }

# Seconds this node waits before it applies a change: the primary none, and the
# replicas one after another, by their order in node_heartbeats.
sub turn {
    return 0 if ($ENV{NODE_ROLE} || 'primary') ne 'replica';
    my $delay = setting('DICT_REPLICA_DELAY', 60, 0);
    my $dbh = $delay ? database() : undef;
    return $delay unless $dbh;
    my ($before) = $dbh->selectrow_array(
        "SELECT COUNT(*) FROM node_heartbeats WHERE node_role = 'replica' AND node_name < ?",
        undef, $ENV{NODE_NAME} || '');
    $dbh->disconnect;
    return $delay * (1 + ($before || 0));
}

sub fingerprint {
    my ($set) = @_;
    return substr sha256_hex(join '', map { "$_\0" . sha256_hex($set->{$_}) . "\n" } sort keys %$set), 0, 16;
}

# Point FreeRADIUS at the files of a directory.
sub write_includes {
    my ($dir) = @_;
    my $text = slurp($INCLUDE);
    die "cannot read $INCLUDE\n" unless defined $text;
    my @lines = grep { !/custom_dictionaries|\Q$STATE\E|\Q$MARKER\E/ } split /\n/, $text;
    pop @lines while @lines && $lines[-1] eq '';
    my $set = read_dir($dir);
    push @lines, '', $MARKER, map { "\$INCLUDE $dir/$_" } sort keys %$set if %$set;
    spew("$INCLUDE.new", join("\n", @lines) . "\n");
    rename "$INCLUDE.new", $INCLUDE or die "cannot write $INCLUDE: $!\n";
}

# FreeRADIUS reads the whole configuration and exits. Prints why it failed.
sub loads {
    my ($set) = @_;
    write_dir($CANDIDATE, $set);
    write_includes($CANDIDATE);
    my $output = `freeradius -C -l stdout 2>&1`;
    return 1 if $? == 0;
    my @errors = grep { /error|dict/i } split /\n/, $output;
    @errors = @errors[-3 .. -1] if @errors > 3;
    print "dictionaries: $_\n" for @errors;
    return 0;
}

sub report {
    my ($set, $state) = @_;
    spew("$STATE/report.new", fingerprint($set) . ":$state\n");
    rename "$STATE/report.new", "$STATE/report";
}

sub start {
    make_path($STATE, { mode => 0755 });
    my ($wanted, $shipped);
    for my $try (1 .. 5) {
        # Any failure, even a missing driver, must leave the node its files.
        ($wanted, $shipped) = eval { database_sets() };
        print "dictionaries: $@" if $@;
        last if $wanted;
        sleep 2;
    }
    my $previous = -d $ACTIVE ? read_dir($ACTIVE) : undef;

    my @choices;
    push @choices, [ $wanted, 'ok', 'the current ones' ] if $wanted;
    push @choices, [ $previous, 'kept', 'the last ones that worked' ] if $previous;
    push @choices, [ $shipped || read_dir($RELEASE), 'kept', 'the files of this release' ];

    my ($chosen, $state);
    for my $choice (@choices) {
        my ($set, $label, $name) = @$choice;
        if (loads($set)) {
            ($chosen, $state) = ($set, $label);
            print "dictionaries: using $name (" . join(', ', sort keys %$set) . ")\n";
            last;
        }
        print "dictionaries: $name do not load\n";
    }
    # Nothing loads: the cause is elsewhere, and FreeRADIUS will say it.
    ($chosen, $state) = ($choices[0][0], 'failed') unless $chosen;

    spew("$STATE/attempted", $wanted ? fingerprint($wanted) : '');
    # Without the database the previous set is what this node should have.
    $state = 'ok' if $state eq 'kept' && !$wanted && $previous && fingerprint($chosen) eq fingerprint($previous);
    # A set that never worked must not replace the last one that did.
    if ($state eq 'failed') {
        write_dir($CANDIDATE, $chosen);
        write_includes($CANDIDATE);
    }
    else {
        write_dir($ACTIVE, $chosen);
        write_includes($ACTIVE);
        remove_tree($CANDIDATE);
    }
    report($chosen, $state);
}

sub watch {
    my $interval = setting('DICT_SYNC_INTERVAL', 30, 1);
    my ($checked_at, $pending, $since, $delay) = (time, '', 0, 0);
    while (1) {
        sleep $interval;
        my $wanted = (eval { database_sets() })[0] or next;
        my $print = fingerprint($wanted);
        my $active = read_dir($ACTIVE);
        if ($print eq fingerprint($active)) {
            # In use, also when a change was undone after it failed to load.
            report($active, 'ok');
            spew("$STATE/attempted", $print);
            $pending = '';
            next;
        }
        next if $print eq (slurp("$STATE/attempted") // '') && time - $checked_at < $RETRY;
        if ($print ne $pending) {
            ($pending, $since, $delay) = ($print, time, turn());
            print "dictionaries: they changed, applying in $delay s\n" if $delay;
        }
        next if time - $since < $delay;

        $checked_at = time;
        spew("$STATE/attempted", $print);
        my $ok = eval { loads($wanted) };
        write_includes($ACTIVE);
        remove_tree($CANDIDATE);
        if ($ok) {
            print "dictionaries: they changed, restarting FreeRADIUS\n";
            kill 'TERM', $ENV{DICT_SERVER_PID} || 1;
            exit 0;
        }
        print "dictionaries: the new ones do not load, still using the previous ones\n";
        report($active, 'kept');
    }
}

my $command = $ARGV[0] || '';
if    ($command eq 'start') { start() }
elsif ($command eq 'watch') { watch() }
else                        { die "usage: dictionaries.pl start|watch\n" }
