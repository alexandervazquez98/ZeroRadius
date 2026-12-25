# Runs scripts/oxidized/input/ssh.rb without Oxidized or net-ssh (#389).
# Started by test_oxidized_host_keys_389.py. Works with Ruby 2.6 or later.
# The same file against the real libraries: ansible/tests/test_oxidized_hostkeys.py.
require 'minitest/autorun'

module Net
  module SSH
    class HostKeyError < StandardError; end
  end
end

module Oxidized
  class SSHBase
    def initialize(node)
      @node = node
    end

    # The stock options that matter here.
    def make_ssh_opts
      { verify_host_key: :always, append_all_supported_algorithms: true }
    end
  end
end

$LOADED_FEATURES << 'oxidized/input/ssh.rb'
module Kernel
  alias original_require require
  def require(name)
    name == 'oxidized/input/ssh' ? false : original_require(name)
  end
end

load File.expand_path('../../../scripts/oxidized/input/ssh.rb', __dir__)

class HostKeysInputTest < Minitest::Test
  Node = Struct.new(:name)
  Key = Struct.new(:ssh_type, :to_blob)

  # The backend: what it stores and how it answers an offered key.
  def backend(type: nil, answer: { 'trusted' => true })
    @asked = []
    asked = @asked
    ZrHostKeys.define_singleton_method(:ask) do |node, offered = nil|
      asked << [node, offered]
      offered ? answer : { 'key_type' => type }
    end
  end

  def options
    Oxidized::SSHBase.new(Node.new('nas-7')).make_ssh_opts
  end

  def check(verifier, signature: true)
    assert verifier.verify(key: Key.new('ssh-ed25519', 'blob'))
    verifier.verify_signature { signature }
  end

  def test_the_stored_type_is_asked_for_first
    backend(type: 'ssh-ed25519')
    assert_equal %w[ssh-ed25519], options[:host_key]
    backend(type: 'ssh-rsa')
    assert_equal %w[rsa-sha2-512 rsa-sha2-256 ssh-rsa], options[:host_key]
    backend
    refute options.key?(:host_key)
  end

  def test_every_connection_checks_the_key
    backend
    assert_instance_of ZrHostKeys::Verifier, options[:verify_host_key]
    assert check(options[:verify_host_key])
    assert_equal ['nas-7', { 'key_type' => 'ssh-ed25519', 'public_key' => ['blob'].pack('m0') }], @asked.last
  end

  def test_a_refused_key_raises_the_reason
    backend(answer: { 'trusted' => false, 'reason' => 'SSH host key changed: x' })
    error = assert_raises(Net::SSH::HostKeyError) { check(options[:verify_host_key]) }
    assert_equal 'SSH host key changed: x', error.message
  end

  def test_a_key_without_a_valid_signature_is_never_reported
    backend
    refute check(options[:verify_host_key], signature: false)
    assert(@asked.none? { |_, offered| offered })
  end
end
