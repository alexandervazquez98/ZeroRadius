# Runs scripts/oxidized/model/cambiumepmp.rb without Oxidized (#370).
# Started by test_oxidized_cambiumepmp_370.py. Works with Ruby 2.6 or later.
require 'json'
require 'minitest/autorun'
require 'socket'
require 'tmpdir'

module Oxidized
  # The part of Oxidized::Model the model uses, in the order Oxidized 1.0.0 runs it.
  class Model
    class << self
      attr_reader :prompt_re

      def blocks
        @blocks ||= Hash.new { |h, k| h[k] = [] }
      end

      def prompt(regex)
        @prompt_re = regex
      end

      def cmd(what, &block)
        what.is_a?(Symbol) ? blocks[what] << block : blocks[:cmd] << [what, block]
      end

      def cfgs
        @cfgs ||= {}
      end

      def cfg(input, &block)
        cfgs[input] = block
      end
    end

    Node = Struct.new(:name, :ip, :auth, :model)
    Logger = Struct.new(:lines) do
      def warn(text)
        lines << text
      end
    end

    def node
      @node ||= Node.new('nas-7')
    end

    def logger
      @logger ||= Logger.new([])
    end

    def run(output)
      out = output.b
      self.class.blocks[:all].each { |b| out = instance_exec(out, 'config show json', &b) }
      self.class.blocks[:secret].each { |b| out = instance_exec(out, 'config show json', &b) }
      _, block = self.class.blocks[:cmd].fetch(0)
      block ? instance_exec(out, &block) : out
    end
  end
end

load File.expand_path('../../../scripts/oxidized/model/cambiumepmp.rb', __dir__)

class CambiumEPMPTest < Minitest::Test
  CONFIG = <<~JSON.chomp.freeze
    {
      "device_props": {
        "systemConfigDeviceName": "Site <A> señal",
        "snmpReadOnlyCommunity": "ro-comm-1",
        "snmpReadWriteCommunity": "rw-comm-2",
        "snmpTrapCommunity": "trap-comm-3",
        "snmpv3UserPassPhrase": "v3-pass-4",
        "cambiumCNSDeviceAgentPassword": "agent-pass-5",
        "cambiumTR069ACSUsername": "acs-user",
        "wirelessInterfaceEncryptionKey": "wpa-key-6",
        "emptyPassword": "",
        "wirelessInterfaceTxPower": "20",
        "radiusTable": [
          {"serverIP": "192.0.2.5", "serverSecret": "radius-secret-7"},
          {"serverIP": "192.0.2.6", "serverSecret": "radius-secret-8"}
        ],
        "sharedKeys": ["list-key-9"],
        "certificate": "-----BEGIN RSA PRIVATE KEY-----\\nprivate-10\\n-----END RSA PRIVATE KEY-----"
      }
    }
  JSON
  SECRETS = %w[ro-comm-1 rw-comm-2 trap-comm-3 v3-pass-4 agent-pass-5 wpa-key-6
               radius-secret-7 radius-secret-8 list-key-9 private-10].freeze

  def setup
    @requests = []
    @status = '204 No Content'
    @server = TCPServer.new('127.0.0.1', 0)
    @thread = Thread.new do
      loop do
        client = @server.accept
        head = +''
        head << client.readline until head.end_with?("\r\n\r\n")
        body = client.read(head[/^content-length: (\d+)/i, 1].to_i)
        @requests << [head, body]
        client.write("HTTP/1.1 #{@status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        client.close
      end
    end
    @home = Dir.mktmpdir
    @token = File.join(@home, 'zr-token-header')
    File.write(@token, "X-ZR-Oxidized-Token: token-1\n")
    ENV['ZR_BACKEND_URL'] = "http://127.0.0.1:#{@server.addr[1]}"
    ENV['ZR_TOKEN_HEADER_FILE'] = @token
  end

  def teardown
    @thread.kill
    @server.close
    FileUtils.remove_entry(@home)
  end

  def session(config)
    "config show json\n#{config}\nSite-A>"
  end

  def test_no_secret_is_stored_in_git
    stored = CambiumEPMP.new.run(session(CONFIG))
    SECRETS.each { |s| refute_includes stored, s }
    props = JSON.parse(stored.dup.force_encoding('UTF-8'))['device_props']
    assert_equal 'Site <A> señal', props['systemConfigDeviceName']
    assert_equal '20', props['wirelessInterfaceTxPower']
    assert_equal 'acs-user', props['cambiumTR069ACSUsername']
    assert_equal '192.0.2.5', props['radiusTable'][0]['serverIP']
    assert_equal '<secret hidden>', props['snmpReadOnlyCommunity']
    assert_equal ['<secret hidden>'], props['sharedKeys']
    assert_equal '', props['emptyPassword']
  end

  def stored_props(props)
    JSON.parse(CambiumEPMP.new.run(session(JSON.generate('device_props' => props))).force_encoding('UTF-8'))['device_props']
  end

  def test_other_secret_names_are_hidden
    names = %w[authPass privPass snmpSNMPv3AuthPass pwd userPwd loginPW wepkey_1 key_1 keyValue
               encryptionKeyHex privateKeyData passHash credential pin wpsPin snmpCommunities]
    stored_props(names.map { |n| [n, 'leak'] }.to_h).each { |name, value| assert_equal '<secret hidden>', value, name }
    assert_equal '<secret hidden>', stored_props('userPin' => 1234)['userPin']
  end

  # Names seen in a real ePMP export.
  def test_the_local_accounts_and_the_web_certificate_are_hidden
    accounts = [{ 'cambiumSysAccountsName' => 'admin', 'cambiumSysAccountsHash' => '$1$leak' }]
    props = stored_props('cambiumSysAccountsTable' => accounts, 'uhttpdMainPem' => 'leak')
    assert_equal [{ 'cambiumSysAccountsName' => 'admin', 'cambiumSysAccountsHash' => '<secret hidden>' }],
                 props['cambiumSysAccountsTable']
    assert_equal '<secret hidden>', props['uhttpdMainPem']
  end

  def test_other_settings_are_kept
    props = { 'watchdogPingInterval' => '5', 'snmpv3UserAuthMethod' => 'md5', 'systemName' => 'x', 'txPower' => '20' }
    assert_equal props, stored_props(props)
  end

  def test_secrets_in_pairs_and_tables_are_hidden
    pair = { 'name' => 'snmpReadOnlyCommunity', 'value' => 'leak' }
    plain = { 'name' => 'txPower', 'value' => '20' }
    props = stored_props('t' => [pair, plain], 'snmpCommunity' => { 'leak' => 'ro' })
    assert_equal [pair.merge('value' => '<secret hidden>'), plain], props['t']
    assert_equal '<secret hidden>', props['snmpCommunity']
  end

  def test_invalid_text_does_not_stop_the_backup
    stored = CambiumEPMP.new.run(session('{"device_props": {"name": "x\\udc00y", "a\\udc00": 1, "psk": "leak"}}'))
    refute_includes stored, 'leak'
  end

  def test_the_original_is_sent_unchanged
    CambiumEPMP.new.run(session(CONFIG))
    assert_equal 1, @requests.size
    head, body = @requests[0]
    assert_match %r{\APOST /internal/oxidized/originals\?node=nas-7 }, head
    assert_match(/^x-zr-oxidized-token: token-1\r$/i, head)
    assert_equal CONFIG.b, body.b
  end

  def test_one_line_json_is_stored_one_field_per_line
    stored = CambiumEPMP.new.run(session(JSON.generate(JSON.parse(CONFIG))))
    assert_operator stored.lines.size, :>, 15
  end

  def test_the_same_configuration_gives_the_same_text
    assert_equal CambiumEPMP.new.run(session(CONFIG)), CambiumEPMP.new.run(session(CONFIG))
  end

  def test_the_git_copy_survives_a_refused_original
    @status = '503 Service Unavailable'
    model = CambiumEPMP.new
    assert_includes model.run(session(CONFIG)), 'systemConfigDeviceName'
    assert_match(/not stored.*503/, model.logger.lines.join)
    SECRETS.each { |s| refute_includes model.logger.lines.join, s }
  end

  def test_the_git_copy_survives_without_a_backend
    ENV['ZR_BACKEND_URL'] = 'http://127.0.0.1:1'
    model = CambiumEPMP.new
    assert_includes model.run(session(CONFIG)), 'systemConfigDeviceName'
    assert_match(/not stored/, model.logger.lines.join)
  end

  def test_an_incomplete_configuration_fails_and_is_not_stored
    ['', '{}', '{"error": "busy"}', CONFIG[0..-40], 'Permission denied'].each do |bad|
      error = assert_raises(RuntimeError) { CambiumEPMP.new.run(session(bad)) }
      SECRETS.each { |s| refute_includes error.full_message(highlight: false), s }
      assert_nil error.cause
    end
    assert_empty @requests
  end

  # The web interface of the radio, over plain HTTP.
  def with_radio(login: '{"stok": "abc123", "userRole": "admin"}', export: [200, CONFIG])
    seen = []
    server = TCPServer.new('127.0.0.1', 0)
    thread = Thread.new do
      loop do
        client = server.accept
        until client.eof?
          head = +''
          head << client.readline until head.end_with?("\r\n\r\n")
          body = client.read(head[/^content-length: (\d+)/i, 1].to_i)
          seen << [head, body]
          status, answer = head =~ %r{\APOST /cgi-bin/luci } ? [200, login] : (head.include?('config_export') ? export : [200, ''])
          cookies = "Set-Cookie: sysauth=c1; path=/\r\nSet-Cookie: other=c2; path=/\r\n"
          client.write("HTTP/1.1 #{status} X\r\n#{cookies}Content-Length: #{answer.bytesize}\r\n\r\n#{answer}")
        end
        client.close
      end
    end
    yield server.addr[1], seen
  ensure
    thread&.kill
    server&.close
  end

  AUTH = { username: 'zr user', password: 'p&ss=1' }.freeze

  def test_the_configuration_is_exported_over_https
    with_radio do |port, seen|
      assert_equal CONFIG.b, CambiumEPMP.new.web_export('127.0.0.1', port, AUTH, tls: false).b
      login, export, logout = seen
      assert_equal 'username=zr+user&password=p%26ss%3D1', login[1]
      assert_match %r{\APOST /cgi-bin/luci/;stok=abc123/admin/config_export }, export[0]
      assert_match(/^cookie: sysauth=c1; other=c2\r$/i, export[0])
      assert_equal 'opts=json', export[1]
      assert_match %r{\APOST /cgi-bin/luci/;stok=abc123/admin/logout }, logout[0]
    end
  end

  def test_a_refused_web_login_fails_without_exporting
    ['{"msg": "auth_failed"}', '<html>login p&ss=1</html>', '{"stok": "../x"}', '[]'].each do |answer|
      with_radio(login: answer) do |port, seen|
        error = assert_raises(RuntimeError) { CambiumEPMP.new.web_export('127.0.0.1', port, AUTH, tls: false) }
        assert_equal 'The radio refused the web login', error.message
        assert_nil error.cause
        assert_equal 1, seen.size
      end
    end
  end

  def test_a_failed_export_fails_and_logs_out
    with_radio(export: [500, 'secret-body']) do |port, seen|
      error = assert_raises(RuntimeError) { CambiumEPMP.new.web_export('127.0.0.1', port, AUTH, tls: false) }
      assert_equal 'The radio answered 500 to the configuration export', error.message
      assert_includes seen.last[0], '/admin/logout'
    end
  end

  # Oxidized runs the cfg block in its HTTP input, then input.cmd.
  def test_the_http_input_uses_the_export
    calls = []
    model = CambiumEPMP.new
    model.define_singleton_method(:web_export) { |*args| calls << args; 'exported' }
    [[nil, 443], [8443, 8443]].each do |configured, used|
      input = Object.new
      input.instance_variable_set(:@node, Oxidized::Model::Node.new('nas-7', '192.0.2.7', AUTH, model))
      input.define_singleton_method(:vars) { |name| name == :https_port ? configured : nil }
      input.instance_exec(&CambiumEPMP.cfgs[:http])
      assert_equal 'exported', input.cmd('config show json')
      assert_equal ['192.0.2.7', used, AUTH], calls.last
    end
  end

  def test_the_prompt_is_not_found_inside_the_configuration
    re = CambiumEPMP.prompt_re
    assert_match re, "Last login\nSite-A>"
    assert_match re, 'My radio 1> '
    refute_match re, "{\n  \"name\": \"Site <A>"
    refute_match re, CONFIG
  end
end
