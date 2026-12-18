# frozen_string_literal: true

require 'fileutils'
require 'json'
require 'time'

require_relative 'compat'
require_relative 'units'
require_relative 'materials'
require_relative 'builder'
require_relative 'readback'

module CAD2SU
  module Bridge
    DEFAULT_WORKSPACE = 'D:/SU'

    @timer_id = nil
    @busy = false

    def self.workspace_dir
      saved = Sketchup.read_default('CAD2SU', 'workspace_dir', DEFAULT_WORKSPACE)
      saved.to_s.empty? ? DEFAULT_WORKSPACE : saved.to_s
    end

    def self.workspace_dir=(dir)
      Sketchup.write_default('CAD2SU', 'workspace_dir', dir.to_s)
      ensure_dirs
      write_env_heartbeat
    end

    def self.jobs_dir
      File.join(workspace_dir, 'jobs')
    end

    def self.results_dir
      File.join(workspace_dir, 'results')
    end

    def self.logs_dir
      File.join(workspace_dir, 'logs')
    end

    def self.ensure_dirs
      [jobs_dir, File.join(jobs_dir, 'done'), File.join(jobs_dir, 'failed'), results_dir, logs_dir].each do |d|
        FileUtils.mkdir_p(d) unless Dir.exist?(d)
      end
    end

    def self.log(msg)
      ensure_dirs
      line = "[#{Time.now.utc.iso8601}] #{msg}\n"
      File.open(File.join(logs_dir, 'su_bridge.log'), 'a:UTF-8') { |f| f.write(line) }
    rescue StandardError
      nil
    end

    def self.write_json_atomic(path, obj)
      tmp = "#{path}.tmp"
      File.open(tmp, 'w:UTF-8') { |f| f.write(JSON.pretty_generate(obj)) }
      FileUtils.mv(tmp, path)
    end

    def self.write_env_heartbeat
      ensure_dirs
      caps = Compat.capabilities
      caps['workspace_dir'] = workspace_dir
      caps['watcher_running'] = !@timer_id.nil?
      write_json_atomic(File.join(results_dir, 'su_env.json'), caps)
    rescue StandardError => e
      log("Heartbeat error: #{e.class}: #{e.message}")
    end

    def self.process_pending_jobs
      return if @busy

      @busy = true
      ensure_dirs
      model = Sketchup.active_model
      return if model.nil?

      job_files = Dir.glob(File.join(jobs_dir, '*.json')).sort
      job_files.each do |jf|
        execute_job_file(model, jf)
      end
      write_env_heartbeat
    ensure
      @busy = false
    end

    def self.execute_job_file(model, job_file)
      raw = File.read(job_file, encoding: 'UTF-8')
      job = JSON.parse(raw)
      jid = job['job_id'].to_s
      action = job['action'].to_s
      payload = job['payload'] || {}

      log("Executing job #{jid} action=#{action}")
      data = case action
             when 'apply_manifest'
               res = Builder.apply_manifest(model, payload)
               res['readback'] = Readback.collect(model)
               res
             when 'clear_cad2su'
               Builder.clear_all_cad2su(model)
             when 'readback_model'
               Readback.collect(model)
             when 'ping'
               Compat.capabilities
             else
               raise ArgumentError, "Unknown action: #{action}"
             end

      result = {
        'job_id' => jid,
        'action' => action,
        'status' => 'ok',
        'finished_at' => Time.now.utc.iso8601,
        'su_version' => Sketchup.version,
        'ruby_version' => RUBY_VERSION,
        'data' => data
      }
      write_json_atomic(File.join(results_dir, "#{jid}.result.json"), result)
      if action == 'readback_model' || action == 'apply_manifest'
        rb = action == 'readback_model' ? data : data['readback']
        write_json_atomic(File.join(results_dir, 'latest_readback.json'), rb) if rb
      end
      FileUtils.mv(job_file, File.join(jobs_dir, 'done', File.basename(job_file)))
      log("Completed job #{jid}")
    rescue StandardError => e
      log("Job failed (#{job_file}): #{e.class}: #{e.message}\n#{e.backtrace.first(5).join("\n")}")
      jid = File.basename(job_file, '.json')
      err_res = {
        'job_id' => jid,
        'status' => 'error',
        'finished_at' => Time.now.utc.iso8601,
        'error' => "#{e.class}: #{e.message}"
      }
      write_json_atomic(File.join(results_dir, "#{jid}.result.json"), err_res) rescue nil
      FileUtils.mv(job_file, File.join(jobs_dir, 'failed', File.basename(job_file))) rescue nil
    end

    def self.start_watcher(interval_sec = 1.0)
      stop_watcher
      @timer_id = UI.start_timer(interval_sec, true) { process_pending_jobs }
      write_env_heartbeat
      log("Watcher started (#{interval_sec}s)")
    end

    def self.stop_watcher
      if @timer_id
        UI.stop_timer(@timer_id)
        @timer_id = nil
        write_env_heartbeat
        log('Watcher stopped')
      end
    end

    def self.prompt_workspace_dir
      chosen = UI.select_directory(title: '选择 CAD2SU 工作区目录', directory: workspace_dir)
      if chosen && Dir.exist?(chosen)
        self.workspace_dir = chosen
        UI.messagebox("CAD2SU 工作区目录已设置为：\n#{workspace_dir}")
      end
    end

    def self.export_readback_now
      model = Sketchup.active_model
      return if model.nil?

      ensure_dirs
      rb = Readback.collect(model)
      out = File.join(results_dir, 'latest_readback.json')
      write_json_atomic(out, rb)
      UI.messagebox("已导出 #{rb['element_count']} 个 CAD2SU 构件的回读数据至：\n#{out}")
    end

    def self.show_status
      caps = Compat.capabilities
      msg = [
        "CAD2SU 建模桥接 v#{CAD2SU::EXTENSION_VERSION}",
        "SketchUp 版本：#{caps['su_version']}（Ruby #{caps['ruby_version']}）",
        "当前工作区：#{workspace_dir}",
        "自动监听状态：#{@timer_id ? '运行中' : '已停止'}"
      ].join("\n")
      UI.messagebox(msg)
    end

    def self.install_menu
      return if @menu_installed

      menu = UI.menu('Extensions').add_submenu('CAD2SU 建模桥接')
      menu.add_item('立即执行待处理任务') { process_pending_jobs }
      menu.add_item('立即导出模型回读数据') { export_readback_now }
      menu.add_item('清空当前模型中的 CAD2SU 构件') {
        res = Builder.clear_all_cad2su(Sketchup.active_model) if Sketchup.active_model
        UI.messagebox("已清空 #{res ? res['removed_count'] : 0} 个 CAD2SU 构件。")
      }
      menu.add_separator
      menu.add_item('开启自动监听 (1秒)') { start_watcher(1.0) }
      menu.add_item('停止自动监听') { stop_watcher }
      menu.add_separator
      menu.add_item('设置工作区目录...') { prompt_workspace_dir }
      menu.add_item('查看桥接状态') { show_status }
      @menu_installed = true
    end
  end

  unless file_loaded?(__FILE__)
    Bridge.install_menu
    Bridge.write_env_heartbeat
    Bridge.start_watcher(1.0)
    file_loaded(__FILE__)
  end
end
