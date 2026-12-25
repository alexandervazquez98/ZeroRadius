# Oxidized SSH input for ZeroRadius (#389): the stock one, plus a check of the
# host key against the keys ZeroRadius stores, the same ones automation uses.
#
# The check runs inside the key exchange: a refused key closes the connection
# before any authentication. The stored key type is asked for first, so a
# device that no longer offers it shows another key and is refused too.
#
# config has "ssh: secure: true". Should this file ever not load, the stock
# input then refuses every unknown key instead of connecting unverified.
require 'oxidized/input/ssh'
require 'json'
require 'net/http'
require 'uri'

module ZrHostKeys
  TOKEN_HEADER_FILE = '/home/oxidized/.config/oxidized/zr-token-header'.freeze

  # Any failure here stops the connection.
  def self.ask(node, offered = nil)
    uri = URI("#{ENV['ZR_BACKEND_URL'] || 'http://backend:8000'}/internal/oxidized/host-keys")
    name, token = File.read(ENV['ZR_TOKEN_HEADER_FILE'] || TOKEN_HEADER_FILE).strip.split(': ', 2)
    if offered
      request = Net::HTTP::Post.new(uri, name => token)
      request.set_form_data(offered.merge('node' => node))
    else
      uri.query = URI.encode_www_form(node: node)
      request = Net::HTTP::Get.new(uri, name => token)
    end
    response = Net::HTTP.start(uri.host, uri.port, open_timeout: 10, read_timeout: 20) { |http| http.request(request) }
    raise "ZeroRadius answered #{response.code}" unless response.is_a?(Net::HTTPSuccess)

    JSON.parse(response.body)
  rescue StandardError => e
    raise Net::SSH::HostKeyError, "SSH host key store cannot be read: not connected (#{e.class})"
  end

  # net-ssh calls verify, then verify_signature, both before authentication.
  class Verifier
    def initialize(node)
      @node = node
    end

    def verify(arguments)
      @key = arguments[:key]
      true
    end

    # Only a key the device proved it holds is reported and accepted.
    def verify_signature
      return false unless yield

      answer = ZrHostKeys.ask(@node, 'key_type' => @key.ssh_type, 'public_key' => [@key.to_blob].pack('m0'))
      raise Net::SSH::HostKeyError, answer['reason'].to_s unless answer['trusted'] == true

      true
    end
  end

  module Options
    def make_ssh_opts
      options = super
      type = ZrHostKeys.ask(@node.name)['key_type']
      options[:host_key] = type == 'ssh-rsa' ? %w[rsa-sha2-512 rsa-sha2-256 ssh-rsa] : [type] if type
      options[:verify_host_key] = Verifier.new(@node.name)
      options
    end
  end
end

Oxidized::SSHBase.prepend(ZrHostKeys::Options)
