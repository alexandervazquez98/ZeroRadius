# Runs scripts/oxidized/model/ios.rb without Oxidized: a banner that does not
# end in a line break leaves the prompt on its line.
# Started by test_oxidized_ios_banner.py. Works with Ruby 2.6 or later.
require 'minitest/autorun'
require 'timeout'

PROMPT = /^([\w.@()-]+[#>]\s?)$/.freeze

# The part of the stock model the shipped one extends.
class IOS
  def self.cfgs
    @cfgs ||= Hash.new { |h, k| h[k] = [] }
  end

  def self.cfg(*inputs, &block)
    inputs.each { |i| cfgs[i] << block }
  end
end

$LOADED_FEATURES << 'oxidized/model/ios.rb'
module Kernel
  alias original_require require
  def require(name)
    name == 'oxidized/model/ios' ? false : original_require(name)
  end
end

load File.expand_path('../../../scripts/oxidized/model/ios.rb', __dir__)

# Oxidized 1.0.0's SSH input: login, expect and cmd, over a scripted device.
class FakeSSH
  Node = Struct.new(:prompt)
  attr_reader :sent

  def initialize(greeting, answers = [])
    @node = Node.new(PROMPT)
    @output = greeting.b
    @answers = answers
    @sent = []
    IOS.cfgs[:ssh].each { |block| instance_exec(&block) }
  end

  def login
    raise 'the shipped model did not replace login'
  end

  def cmd(text, expected = @node.prompt)
    @sent << text
    @output = (@answers.shift || '').b
    expect(expected)
    @output
  end

  private

  def expect(*regexps)
    regexps.flatten.find { |re| @output.match(re) } || raise(Timeout::Error)
  end
end

class IOSTest < Minitest::Test
  def test_prompt_on_its_own_line_sends_nothing
    ["SW-1#", "\r\nSW-1>", "Only authorized staff\r\n\r\nSW-1#"].each do |greeting|
      ssh = FakeSSH.new(greeting)
      ssh.login
      assert_empty ssh.sent, greeting
    end
  end

  def test_prompt_after_the_banner_on_the_same_line
    [" AUTHORIZED STAFF ONLY SW1#", " AUTHORIZED STAFF ONLY Site_North# "].each do |greeting|
      ssh = FakeSSH.new(greeting, ["\r\nSW1#"])
      ssh.login
      assert_equal [''], ssh.sent, greeting
    end
  end

  def test_the_answer_to_enter_must_have_the_prompt_on_its_own_line
    ssh = FakeSSH.new(' see rule# ', ['still the banner'])
    assert_raises(Timeout::Error) { ssh.login }
  end

  def test_a_banner_without_a_prompt_still_fails
    ['AUTHORIZED STAFF ONLY', "SW1# trailing text", '#########', "**** #\r\n"].each do |greeting|
      assert_raises(Timeout::Error, greeting) { FakeSSH.new(greeting).login }
    end
  end

  def test_telnet_is_unchanged
    assert_empty IOS.cfgs[:telnet]
  end
end
