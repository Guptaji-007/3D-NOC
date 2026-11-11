/*
 * Noxim - the NoC Simulator
 *
 * (C) 2005-2010 by the University of Catania
 * For the complete list of authors refer to file ../doc/AUTHORS.txt
 * For the license applied to these sources refer to file ../doc/LICENSE.txt
 *
 * This file contains the implementation of the top-level of Noxim
 *
 *
 * Edit by Amin Norollah @BALRUG and Danesh Derafshi(2018 Feb 20)
 * Pipeline Router
 */
#include "NoximMain.h"
#include "NoximNoC.h"
#include "NoximGlobalStats.h"
#include "NoximCmdLineParser.h"
#include "NoximLog.h"
#include <sys/stat.h>
#include <sys/wait.h>
#include <cstdio>

using namespace std;

static string shellQuote(const char *value)
{
	string quoted = "'";
	for (const char *cursor = value; *cursor; ++cursor) {
		if (*cursor == '\'')
			quoted += "'\\''";
		else
			quoted += *cursor;
	}
	return quoted + "'";
}

// need to be globally visible to allow "-volume" simulation stop
unsigned int drained_volume;
// Log file stream
ofstream results_log_pwr_router;    //Initial in NoximLog, record in thermal_IF.cpp
ofstream results_log_pwr_mac;
ofstream results_log_pwr_mem;
ofstream transient_log_throughput;  //Initial in NoximLog, record in NoximNoC.cpp
ofstream log_get_error;
ofstream transient_topology;
ofstream static_log_power;
ofstream temp_tei_power;
// Initialize global configuration parameters (can be overridden with command-line arguments)
int                          NoximGlobalParams::verbose_mode                  = DEFAULT_VERBOSE_MODE;
int                          NoximGlobalParams::trace_mode                    = DEFAULT_TRACE_MODE;
char                         NoximGlobalParams::trace_filename[128]           = DEFAULT_TRACE_FILENAME;
int                          NoximGlobalParams::mesh_dim_x                    = DEFAULT_MESH_DIM_X;
int                          NoximGlobalParams::mesh_dim_y                    = DEFAULT_MESH_DIM_Y;
int                          NoximGlobalParams::mesh_dim_z                    = DEFAULT_MESH_DIM_Z;
int                          NoximGlobalParams::num_vcs			              = DEFAULT_NUM_VC;				// added by Amin Norollah
int                          NoximGlobalParams::buffer_depth                  = DEFAULT_BUFFER_DEPTH;
int                          NoximGlobalParams::min_packet_size               = DEFAULT_MIN_PACKET_SIZE;
int                          NoximGlobalParams::max_packet_size               = DEFAULT_MAX_PACKET_SIZE;
int                          NoximGlobalParams::routing_algorithm             = DEFAULT_ROUTING_ALGORITHM;
char                         NoximGlobalParams::routing_table_filename[128]   = DEFAULT_ROUTING_TABLE_FILENAME;
int                          NoximGlobalParams::selection_strategy            = DEFAULT_SELECTION_STRATEGY;
float                        NoximGlobalParams::packet_injection_rate         = DEFAULT_PACKET_INJECTION_RATE;
float                        NoximGlobalParams::probability_of_retransmission = DEFAULT_PROBABILITY_OF_RETRANSMISSION;
int                          NoximGlobalParams::traffic_distribution          = DEFAULT_TRAFFIC_DISTRIBUTION;
char                         NoximGlobalParams::traffic_table_filename[128]   = DEFAULT_TRAFFIC_TABLE_FILENAME;
int                          NoximGlobalParams::simulation_time               = DEFAULT_SIMULATION_TIME;
int                          NoximGlobalParams::traffic_epoch_cycles          = 0;
bool                         NoximGlobalParams::epoch_temp                    = false;
// 512 Niagara2 tiles x POWER_SCALING draw kilowatts; HotSpot's steady state is
// linear in power (leakage off), so one factor sets the range. 0.037 with the
// HotSpot silicon/TIM resistivities (NoximParameters.h): graph3, 16x8x4, the
// static mapping's hottest epoch ~98 C, PAIR ~96 C, layers ~4 C apart (45 C
// ambient)
double                       NoximGlobalParams::epoch_temp_scale              = 0.037;
char                         NoximGlobalParams::traffic_epoch_dir[256]        = "";
char                         NoximGlobalParams::traffic_epoch_generator[256]  = "generate_epoch_traffic.py";
char                         NoximGlobalParams::traffic_epoch_candidate[256]  = "";
char                         NoximGlobalParams::traffic_epoch_ledger[256]     = "";
char                         NoximGlobalParams::traffic_epoch_mapper[256]     = "";
char                         NoximGlobalParams::traffic_epoch_graph[256]      = "";
int                          NoximGlobalParams::stats_warm_up_time            = DEFAULT_STATS_WARM_UP_TIME;
int                          NoximGlobalParams::rnd_generator_seed            = time(NULL);
bool                         NoximGlobalParams::detailed                      = DEFAULT_DETAILED;
float                        NoximGlobalParams::dyad_threshold                = DEFAULT_DYAD_THRESHOLD;
unsigned int                 NoximGlobalParams::max_volume_to_be_drained      = DEFAULT_MAX_VOLUME_TO_BE_DRAINED;
vector <pair <int, double> > NoximGlobalParams::hotspots;
int                          NoximGlobalParams::dw_layer_sel                  = DEFAULT_DW_LAYER_SEL;
int                          NoximGlobalParams::throt_type                    = DEFAULT_THROTTLING_TYPE;
int                          NoximGlobalParams::down_level                    = DEFAULT_DOWN_LEVEL;
float	                     NoximGlobalParams::throt_ratio	                  = DEFAULT_THROTTLING_RATIO;
bool                         NoximGlobalParams::buffer_alloc                  = DEFAULT_BUFFER_ALLOC;
int                          NoximGlobalParams::vertical_link                 = DEFAULT_VERTICAL_LINK;
bool                         NoximGlobalParams::cascade_node                  = DEFAULT_CASCADE_NODE;
bool                         NoximGlobalParams::Mcascade                      = DEFAULT_MCASCADE;
int                          NoximGlobalParams::Mcascade_step                 = 0;
bool                         NoximGlobalParams::beltway                       = DEFAULT_BELTWAY;
float                        NoximGlobalParams::beltway_trigger               = TEMP_THRESHOLD; 
bool                         NoximGlobalParams::Mbeltway                      = DEFAULT_MBELTWAY;
bool                         NoximGlobalParams::Sbeltway                      = DEFAULT_SBELTWAY;
int                          NoximGlobalParams::Sbeltway_ring                 = 0;
int                          NoximGlobalParams::ROC_UP                        = 4;
int                          NoximGlobalParams::ROC_DOWN                      = 3;
float                        NoximGlobalParams::beltway_ratio                 = 0.25;
bool                         NoximGlobalParams::Log_all_Temp                  = false;
int                          NoximGlobalParams::clean_stage_time              = 3000;
bool                         NoximGlobalParams::cal_temp                      = DEFAULT_CAL_TEMP;
int                          NoximGlobalParams::br_sel                        = INVALID_SELECTION;
bool                         NoximGlobalParams::message_level                 = DEFAULT_MESSAGE_LEVEL;
bool                         NoximGlobalParams::arch_router		              = DEFAULT_A_ROUTER;
bool                         NoximGlobalParams::arch_rc						  = DEFAULT_ROUTING_COMPUTATION;
bool                         NoximGlobalParams::arch_sa				          = DEFAULT_SWITCH_ALLOCATION;
bool                         NoximGlobalParams::arch_with_credit	          = DEFAULT_A_WITH_CREDIT;
int                          NoximGlobalParams::dynamic_throt_case			  = 0;

//---------------------------------------------------------------------------

int sc_main(int arg_num, char *arg_vet[])
//int main()		//for windows
{
    // TEMP
    drained_volume = 0;

	////////////////////////////////////////
	////	Noxim - the NoC Simulator	////
	////	(C) University of Catania	////
	////            version IUST		////
	////			Baseline NOC		////
	////////////////////////////////////////
	
    // Handle command-line arguments
	cout << "\t//////////////////////////////////////////// "<< endl;
	cout << "\t////\tNoxim - the NoC Simulator\t//// "<< endl;
	cout << "\t////\t(C) University of Catania\t//// "<< endl;
	cout << "\t//////////////////////////////////////////// " << endl;
	cout << "\t//////////////////////////////////////////// " << endl;
	cout << "\t////\t\tversion IUST\t\t//// "<< endl;
	cout << "\t//////////////////////////////////////////// "<< endl << endl << endl;

    parseCmdLine(arg_num, arg_vet);			//for linux

    // Signals
    sc_clock clock("clock", 1, SC_NS);
    sc_signal <bool> reset;

    // NoC instance
    NoximNoC *n = new NoximNoC("NoC");
    n->clock(clock);
    n->reset(reset);

	//Log files
	NoximLog log;
	if(!mkdir("results",0777)) cout<<"Making new directory results"<<endl;
	//if (!_mkdir("results")) cout << "Making new directory results" << endl;
	if (NoximGlobalParams::trace_mode)log.TraceSignal(n);
	log.PowerLog();//Transient power tracefile 
	log.Throughput();
	log.staticPowerLog();
	
    // Reset the chip and run the simulation
    reset.write(1);
    cout << "Reset...";
    srand(NoximGlobalParams::rnd_generator_seed);	// time(NULL));
	//DEFAULT_RESET_TIME = # of simulation cycle
    sc_start(DEFAULT_RESET_TIME * CYCLE_PERIOD + 1, SC_NS);
    reset.write(0);
	cout << "done!\nNow running for " << NoximGlobalParams::simulation_time << " cycles..." << endl;
	cout << "|----------------------- ProgressBar ----------------------|" << endl;
	// sc_start( TEMP_REPORT_PERIOD - DEFAULT_RESET_TIME * CYCLE_PERIOD  , SC_NS);
	// int i;
	// for ( i = TEMP_REPORT_PERIOD ; i < NoximGlobalParams::simulation_time ; i += TEMP_REPORT_PERIOD ){
		// reset.write(1);
		// sc_start( DEFAULT_RESET_TIME * CYCLE_PERIOD , SC_NS);
		// reset.write(0);
		// cout<<getCurrentCycleNum()<<": Reset done."<<endl;
		// sc_start( TEMP_REPORT_PERIOD - DEFAULT_RESET_TIME * CYCLE_PERIOD  , SC_NS);
		// cout<<getCurrentCycleNum()<<" cycles run"<<endl;
		
		
	// }
	// sc_start(NoximGlobalParams::simulation_time * CYCLE_PERIOD - getCurrentCycleNum() , SC_NS);
	if (NoximGlobalParams::traffic_epoch_cycles > 0 &&
	    NoximGlobalParams::traffic_epoch_dir[0] != '\0') {
		const int target_cycle = getCurrentCycleNum() + NoximGlobalParams::simulation_time;
		int epoch = 0;
		// Set once the generator reports that every application has been armed
		// for its full runtime. The simulation keeps running so in-flight
		// traffic can drain, but there is nothing left to regenerate.
		bool workload_complete = false;
		while (getCurrentCycleNum() < target_cycle) {
			int remaining = target_cycle - getCurrentCycleNum();
			int chunk = min(remaining, NoximGlobalParams::traffic_epoch_cycles);
			sc_start(chunk * CYCLE_PERIOD, SC_NS);

			if (getCurrentCycleNum() < target_cycle) {
				char epoch_filename[512];
				char state_filename[512];
				snprintf(epoch_filename, sizeof(epoch_filename), "%s/traffic_epoch_%03d.txt",
					NoximGlobalParams::traffic_epoch_dir, ++epoch);
				snprintf(state_filename, sizeof(state_filename), "%s/runtime_state_epoch_%03d.json",
					NoximGlobalParams::traffic_epoch_dir, epoch);
				if (!n->writeRuntimeState(state_filename, epoch, getCurrentCycleNum()))
					cout << "Could not write runtime state " << state_filename << endl;
				// Once the workload is complete there is nothing to regenerate,
				// but the state is still written every epoch: the drain phase is
				// part of the run, and per-epoch measurements (hot spots, for
				// one) must cover all of it, not stop at the last regeneration.
				if (workload_complete)
					continue;
				const char *candidate = NoximGlobalParams::traffic_epoch_candidate[0] != '\0'
					? NoximGlobalParams::traffic_epoch_candidate
					: NoximGlobalParams::traffic_table_filename;
				string generator_command = "python3 " + shellQuote(NoximGlobalParams::traffic_epoch_generator)
					+ " --state " + shellQuote(state_filename)
					+ " --output " + shellQuote(epoch_filename)
					+ " --epoch-cycles " + to_string(NoximGlobalParams::traffic_epoch_cycles);
				// Ledger-driven generator (Phase 3). Falls back to the older
				// candidate-template interface when no ledger is configured.
				if (NoximGlobalParams::traffic_epoch_ledger[0] != '\0')
					generator_command += " --ledger " + shellQuote(NoximGlobalParams::traffic_epoch_ledger);
				else
					generator_command += " --candidate " + shellQuote(candidate);
				// Phase 3b: also re-run the mapper so pending applications are
				// re-placed into the cores that are actually free right now.
				if (NoximGlobalParams::traffic_epoch_mapper[0] != '\0' &&
				    NoximGlobalParams::traffic_epoch_graph[0] != '\0') {
					generator_command += " --mapper " + shellQuote(NoximGlobalParams::traffic_epoch_mapper)
						+ " --graph " + shellQuote(NoximGlobalParams::traffic_epoch_graph)
						+ " --epoch-index " + to_string(epoch);
				}
				int generator_status = system(generator_command.c_str());
				int generator_code = (generator_status == -1)
					? -1 : WEXITSTATUS(generator_status);
				// Exit code 2 means the workload is finished, which is normal
				// termination rather than a failure.
				if (generator_code == 2) {
					workload_complete = true;
					cout << "Workload complete at cycle " << getCurrentCycleNum()
					     << "; no further traffic regeneration" << endl;
				} else if (generator_code != 0)
					cout << "Traffic generator failed for epoch " << epoch << endl;
				if (workload_complete) {
					// Leave the current table in place and drain.
				} else if (n->reloadTraffic(epoch_filename))
					cout << "Reloaded traffic epoch " << epoch << " at cycle "
					     << getCurrentCycleNum() << endl;
				else
					cout << "No valid traffic epoch " << epoch << " at cycle "
					     << getCurrentCycleNum() << "; keeping current table" << endl;
			}
		}
		// The loop writes no state at the final cycle (there is nothing left to
		// regenerate). This one lets the per-tile counters be checked against
		// the end-of-run statistics below, which cover the same cycles. Its
		// name is outside runtime_state_epoch_*, so nothing that reads the
		// per-epoch states sees it.
		char final_filename[512];
		snprintf(final_filename, sizeof(final_filename), "%s/runtime_state_final.json",
			NoximGlobalParams::traffic_epoch_dir);
		if (!n->writeRuntimeState(final_filename, epoch + 1, getCurrentCycleNum()))
			cout << "Could not write runtime state " << final_filename << endl;
	} else {
		sc_start(NoximGlobalParams::simulation_time * CYCLE_PERIOD , SC_NS);
	}

    // Close the simulation
	cout << "Noxim simulation completed."                        << endl;
    cout << " ( " << getCurrentCycleNum() << " cycles executed)" << endl;
    
	if (NoximGlobalParams::trace_mode)log.TraceEnd();
	log.BufferLog(n);
	log.TrafficLog(n);
	log.PowerLogEnd();
	log.ThroughputEnd();
	log.staticPowerLogEnd();
	
    // Show statistics
    NoximGlobalStats gs(n);
    gs.showStats( NoximGlobalParams::detailed);
    if ((NoximGlobalParams::max_volume_to_be_drained > 0) && getCurrentCycleNum() >= NoximGlobalParams::simulation_time ) {
	cout << "\nWARNING! the number of flits specified with -volume option" << endl;
	cout << "has not been reached."                                        << endl;
	cout << "You might want to try an higher value of simulation cycles"   << endl;
	cout << "using -sim option."                                           << endl;
	cout << "\n Effective drained volume: "   << drained_volume            << endl;
    }

	return 0;
}
