# Oxidized model for Cambium ePMP radios (ZeroRadius #370). Replaces the stock
# model of the same name, which removes no secret.
#
# The whole configuration comes as JSON, from "config show json" over SSH or from
# the export of the web interface over HTTPS (the only one of the two that
# accepts RADIUS accounts on the radio tested). ZeroRadius gets it unchanged and
# stores it encrypted; the Git repository gets it without secrets.
#
# Keep it in one file that requires only the standard library: when a custom
# model cannot be loaded, Oxidized uses the stock one without a warning.
require 'json'
require 'net/http'
require 'uri'

class CambiumEPMP < Oxidized::Model
  # Wide on purpose: a setting hidden by mistake is still in the original.
  SECRET_NAME = /pass|pwd|pw\d*\z|secret|communit|psk|token|key|cred|hash|pem\z|(?-i:Pin|PIN|\Apin|_pin)\d*\z/i.freeze
  PRIVATE_KEY = /-----BEGIN [A-Z ]*PRIVATE KEY-----/.freeze
  HIDDEN = '<secret hidden>'.freeze
  TOKEN_HEADER_FILE = '/home/oxidized/.config/oxidized/zr-token-header'.freeze

  # Not a ">" inside the configuration, which would cut it short.
  prompt(/^[^{}"\r\n]*>\s?\z/)

  cmd :all do |out|
    config = complete_json(out)
    send_original(config)
    config
  end

  # Used when vars.remove_secret is on (ZeroRadius always sets it).
  cmd :secret do |config|
    JSON.pretty_generate(hide_secrets(parse(config))) + "\n"
  end

  cmd 'config show json'

  cfg :ssh do
    pre_logout 'exit'
  end

  # Runs in Oxidized's HTTP input: its command becomes the web export.
  cfg :http do
    define_singleton_method(:cmd) do |_command|
      @node.model.web_export(@node.ip, vars(:https_port) || 443, @node.auth)
    end
  end

  LOGIN = '/cgi-bin/luci'.freeze

  # The certificate is not checked: radios ship a self-signed one.
  def web_export(host, port, auth, tls: true)
    Net::HTTP.start(host, port, use_ssl: tls, verify_mode: OpenSSL::SSL::VERIFY_NONE,
                                open_timeout: 10, read_timeout: 30) do |http|
      login = http.post(LOGIN, URI.encode_www_form(username: auth[:username], password: auth[:password]))
      admin = "#{LOGIN}/;stok=#{session_token(login.body)}/admin"
      cookies = (login.get_fields('set-cookie') || []).map { |c| c[/\A[^;]*/] }.join('; ')
      begin
        export = http.post("#{admin}/config_export", 'opts=json', 'Cookie' => cookies)
        raise "The radio answered #{export.code} to the configuration export" unless export.is_a?(Net::HTTPOK)

        export.body
      ensure
        log_out(http, admin, cookies)
      end
    end
  end

  # The radio keeps a limited number of sessions.
  def log_out(http, admin, cookies)
    http.post("#{admin}/logout", '', 'Cookie' => cookies)
  rescue StandardError => e
    logger.warn "#{node.name}: web session not closed (#{e.class})"
  end

  def session_token(answer)
    json = parse(answer)
    token = json['stok'] if json.is_a?(Hash)
    raise 'The radio refused the web login' unless token.is_a?(String) && token.match?(/\A\w+\z/)

    token
  end

  # The configuration without the echoed command and the prompt. An incomplete
  # one fails the backup instead of being stored as a good one.
  def complete_json(out)
    first = out.index('{')
    last = out.rindex('}')
    config = first && last && last > first ? out[first..last] : ''
    # The parser's own error quotes the configuration, so it is not passed on.
    json = parse(config)
    unless json.is_a?(Hash) && json['device_props'].is_a?(Hash)
      raise 'The radio did not return a complete configuration'
    end

    config
  end

  # nil when it is not JSON.
  def parse(text)
    JSON.parse(text.to_s.dup.force_encoding('UTF-8').scrub)
  rescue JSON::ParserError
    nil
  end

  def hide_secrets(value)
    case value
    when Hash then hide_in_object(value)
    when Array then value.map { |v| hide_secrets(v) }
    when String
      text = value.scrub
      PRIVATE_KEY.match?(text) ? HIDDEN : text
    else value
    end
  end

  def hide_in_object(object)
    # {"name": "snmpCommunity", "value": "..."}
    secret_pair = object.any? { |k, v| k.scrub.match?(/\A(?:name|key|param|parameter)\z/i) && v.is_a?(String) && secret_name?(v) }
    object.map do |name, v|
      secret = secret_name?(name) || (secret_pair && name.scrub.match?(/\Aval(?:ue)?\z/i))
      [name.scrub, secret ? hide_all(v) : hide_secrets(v)]
    end.to_h
  end

  def secret_name?(name)
    SECRET_NAME.match?(name.scrub)
  end

  # Everything under a secret name, but whether it is set stays visible.
  def hide_all(value)
    case value
    when nil, true, false, '', {} then value
    when Array then value.map { |v| hide_all(v) }
    else HIDDEN
    end
  end

  # A failure here never stops the Git backup: the panel shows when the last
  # original arrived.
  def send_original(config)
    uri = URI("#{ENV['ZR_BACKEND_URL'] || 'http://backend:8000'}/internal/oxidized/originals")
    uri.query = URI.encode_www_form(node: node.name)
    name, token = File.read(ENV['ZR_TOKEN_HEADER_FILE'] || TOKEN_HEADER_FILE).strip.split(': ', 2)
    request = Net::HTTP::Post.new(uri, name => token, 'Content-Type' => 'application/octet-stream')
    request.body = config
    response = Net::HTTP.start(uri.host, uri.port, open_timeout: 10, read_timeout: 20) { |http| http.request(request) }
    return if response.is_a?(Net::HTTPSuccess)

    logger.warn "#{node.name}: original configuration not stored, ZeroRadius answered #{response.code}"
  rescue StandardError => e
    logger.warn "#{node.name}: original configuration not stored (#{e.class})"
  end
end
