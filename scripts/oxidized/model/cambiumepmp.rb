# Oxidized model for Cambium ePMP radios (ZeroRadius #370). Replaces the stock
# model of the same name, which removes no secret.
#
# "config show json" over SSH returns the whole configuration. ZeroRadius gets
# it unchanged and stores it encrypted; the Git repository gets it without
# secrets.
#
# Keep it in one file that requires only the standard library: when a custom
# model cannot be loaded, Oxidized uses the stock one without a warning.
require 'json'
require 'net/http'
require 'uri'

class CambiumEPMP < Oxidized::Model
  # Wide on purpose: a setting hidden by mistake is still in the original.
  SECRET_NAME = /pass|pwd|pw\d*\z|secret|communit|psk|token|key|cred|(?-i:Pin|PIN|\Apin|_pin)\d*\z/i.freeze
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
    JSON.pretty_generate(hide_secrets(JSON.parse(config.dup.force_encoding('UTF-8').scrub))) + "\n"
  end

  cmd 'config show json'

  cfg :ssh do
    pre_logout 'exit'
  end

  # The configuration without the echoed command and the prompt. An incomplete
  # one fails the backup instead of being stored as a good one.
  def complete_json(out)
    first = out.index('{')
    last = out.rindex('}')
    config = first && last && last > first ? out[first..last] : ''
    # The parser's own error quotes the configuration, so it is not passed on.
    raise 'config show json did not return a complete configuration' unless json_object?(config)

    config
  end

  def json_object?(text)
    config = JSON.parse(text.dup.force_encoding('UTF-8').scrub)
    config.is_a?(Hash) && !config.empty?
  rescue JSON::ParserError
    false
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
