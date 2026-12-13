// PlanSys2 action performers for ReplanCell.
//
// A performer is a thin proxy between the PlanSys2 executor and the cell: when the
// executor hands it an action, it asks the cell simulator (topic /cell/cmd) to run it
// and reports completion when the simulator says the action ended (topic /cell/done).
// Whether the action succeeds, and how long it really takes, is decided by the cell,
// never by the plan: that is what makes the plan and the world drift apart.
//
// Messages are JSON in std_msgs/String so the Python side needs no generated types:
//   /cell/cmd  {"op": "start"|"cancel", "performer", "action", "args", "planned"}
//   /cell/done {"performer", "success", "status"}

#include <chrono>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <vector>

#include "plansys2_executor/ActionExecutorClient.hpp"
#include "rclcpp/rclcpp.hpp"
#include "std_msgs/msg/string.hpp"

using namespace std::chrono_literals;

namespace
{
std::string json_escape(const std::string & s)
{
  std::string out;
  for (char c : s) {
    if (c == '"' || c == '\\') {out += '\\';}
    out += c;
  }
  return out;
}

// Minimal extraction of "key": value from the flat JSON the simulator sends.
std::optional<std::string> json_field(const std::string & js, const std::string & key)
{
  auto k = js.find("\"" + key + "\"");
  if (k == std::string::npos) {return std::nullopt;}
  auto c = js.find(':', k);
  if (c == std::string::npos) {return std::nullopt;}
  auto v = js.find_first_not_of(" ", c + 1);
  if (v == std::string::npos) {return std::nullopt;}
  if (js[v] == '"') {
    auto e = js.find('"', v + 1);
    return js.substr(v + 1, e - v - 1);
  }
  auto e = js.find_first_of(",}", v);
  return js.substr(v, e - v);
}
}  // namespace

class CellPerformer : public plansys2::ActionExecutorClient
{
public:
  CellPerformer(const std::string & node_name, const std::string & action)
  : plansys2::ActionExecutorClient(node_name)
  {
    set_parameter(rclcpp::Parameter("action_name", action));
  }

  plansys2::CallbackReturnT on_configure(const rclcpp_lifecycle::State & state) override
  {
    cmd_pub_ = create_publisher<std_msgs::msg::String>("/cell/cmd", rclcpp::QoS(50).reliable());
    done_sub_ = create_subscription<std_msgs::msg::String>(
      "/cell/done", rclcpp::QoS(50).reliable(),
      [this](std_msgs::msg::String::SharedPtr msg) {
        auto who = json_field(msg->data, "performer");
        if (!who || *who != get_name()) {return;}
        std::lock_guard<std::mutex> lock(mutex_);
        done_success_ = json_field(msg->data, "success").value_or("false") == "true";
        done_status_ = json_field(msg->data, "status").value_or("");
        done_ = true;
      });
    // do_work is polled by a timer of our own: the period is ours to choose.
    poll_timer_ = create_wall_timer(50ms, [this]() {poll();});
    poll_timer_->cancel();
    return ActionExecutorClient::on_configure(state);
  }

  plansys2::CallbackReturnT on_activate(const rclcpp_lifecycle::State & state) override
  {
    {
      std::lock_guard<std::mutex> lock(mutex_);
      done_ = false;
      running_ = true;
    }
    send_cmd("start");
    poll_timer_->reset();
    return ActionExecutorClient::on_activate(state);
  }

  plansys2::CallbackReturnT on_deactivate(const rclcpp_lifecycle::State & state) override
  {
    poll_timer_->cancel();
    bool was_running;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      was_running = running_ && !done_;
      running_ = false;
    }
    if (was_running) {send_cmd("cancel");}   // cancelled by the executor
    return ActionExecutorClient::on_deactivate(state);
  }

private:
  void do_work() override {}

  void poll()
  {
    bool done, ok;
    std::string status;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (!running_ || !done_) {return;}
      done = done_; ok = done_success_; status = done_status_;
      running_ = false;
    }
    poll_timer_->cancel();
    if (done) {finish(ok, 1.0, status);}
  }

  void send_cmd(const std::string & op)
  {
    std::ostringstream js;
    js << "{\"op\": \"" << op << "\", \"performer\": \"" << get_name() << "\", "
       << "\"action\": \"" << json_escape(get_action_name()) << "\", \"args\": [";
    const auto & args = get_arguments();
    for (size_t i = 0; i < args.size(); ++i) {
      js << (i ? ", " : "") << "\"" << json_escape(args[i]) << "\"";
    }
    js << "], \"planned\": " << get_planned_duration() << "}";
    std_msgs::msg::String msg;
    msg.data = js.str();
    cmd_pub_->publish(msg);
  }

  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr cmd_pub_;
  rclcpp::Subscription<std_msgs::msg::String>::SharedPtr done_sub_;
  rclcpp::TimerBase::SharedPtr poll_timer_;
  std::mutex mutex_;
  bool running_ {false};
  bool done_ {false};
  bool done_success_ {false};
  std::string done_status_;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  auto params = std::make_shared<rclcpp::Node>("cell_performers_params");
  auto actions = params->declare_parameter<std::vector<std::string>>(
    "actions", {"move", "load-agv", "unload-agv", "load-machine", "cnc-process",
      "oven-treat", "unload-machine", "store"});
  auto copies = params->declare_parameter<int>("copies", 3);

  rclcpp::executors::MultiThreadedExecutor exec(rclcpp::ExecutorOptions(), 4);
  std::vector<std::shared_ptr<CellPerformer>> nodes;
  for (const auto & a : actions) {
    std::string base = a;
    for (auto & ch : base) {if (ch == '-') {ch = '_';}}
    for (int i = 0; i < copies; ++i) {
      auto n = std::make_shared<CellPerformer>(base + "_" + std::to_string(i + 1), a);
      n->trigger_transition(lifecycle_msgs::msg::Transition::TRANSITION_CONFIGURE);
      exec.add_node(n->get_node_base_interface());
      nodes.push_back(n);
    }
  }
  RCLCPP_INFO(params->get_logger(), "%zu performers ready", nodes.size());
  exec.spin();
  rclcpp::shutdown();
  return 0;
}
