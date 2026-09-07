/*
 * Noxim - the NoC Simulator
 *
 * (C) 2005-2010 by the University of Catania
 * For the complete list of authors refer to file ../doc/AUTHORS.txt
 * For the license applied to these sources refer to file ../doc/LICENSE.txt
 *
 * This file contains the implementation of the global traffic table
 */

#include "NoximGlobalTrafficTable.h"
#include <fstream>
#include <map>

NoximGlobalTrafficTable::NoximGlobalTrafficTable()
{
}

bool NoximGlobalTrafficTable::load(const char *fname)
{
	cout<<"Loading traffic table: ..."<<endl;
    // Open file
    ifstream fin(fname, ios::in);
    if (!fin)
	return false;

    // Initialize variables
    traffic_table.clear();
	hash_traffic_table.resize( MAX_ID + 1 );
	for( int i = 0 ; i < hash_traffic_table.size() ; i++ )
		hash_traffic_table[i].clear();
    // Cycle reading file
    while (!fin.eof()) {
	char line[512];
	fin.getline(line, sizeof(line) - 1);
	
	if (line[0] != '\0') {
	    if (line[0] != '%') {
		int src, dst;	// Mandatory
		float pir, por;
		int t_on, t_off, t_period;

		int params =
		    sscanf(line, "%d %d %f %f %d %d %d", &src, &dst, &pir,
			   &por, &t_on, &t_off, &t_period);
		if (params >= 2) {
		    // Create a communication from the parameters read on the line
		    NoximCommunication communication;

		    // Mandatory fields
		    communication.src = src;
		    communication.dst = dst;

		    // Custom PIR
		    if (params >= 3 && pir >= 0 && pir <= 1)
				communication.pir = pir;
		    else
				communication.pir = NoximGlobalParams::packet_injection_rate;

		    // Custom POR
		    if (params >= 4 && por >= 0 && por <= 1)
				communication.por = por;
		    else
				communication.por = communication.pir;	// NoximGlobalParams::probability_of_retransmission;

		    // Custom Ton
		    if (params >= 5 && t_on >= 0)
				communication.t_on = t_on;
		    else
				communication.t_on = 0;

		    // Custom Toff
		    if (params >= 6 && t_off >= 0) {
			assert(t_off > t_on);
			communication.t_off = t_off;
		    } else
			communication.t_off =
			    DEFAULT_RESET_TIME +
			    NoximGlobalParams::simulation_time;

		    // Custom Tperiod
		    if (params >= 7 && t_period > 0) {
			assert(t_period > t_off);
			communication.t_period = t_period;
		    } else
			communication.t_period =
			    DEFAULT_RESET_TIME +
			    NoximGlobalParams::simulation_time;

		    // Add this communication to the vector of communications
		    //traffic_table.push_back(communication);
			hash_traffic_table[src].push_back(communication);
		}
	    }
	}

    }
    return true;
}

bool NoximGlobalTrafficTable::reload(const char *fname)
{
	NoximGlobalTrafficTable candidate;
	if (!candidate.load(fname))
		return false;

	hash_traffic_table.swap(candidate.hash_traffic_table);
	traffic_table.swap(candidate.traffic_table);
	return true;
}

bool NoximGlobalTrafficTable::writeRuntimeState(const char *fname, int epoch, int cycle) const
{
	ofstream fout(fname, ios::out | ios::trunc);
	if (!fout.is_open())
		return false;

	struct SourceState {
		int first_on = 0;
		int last_off = 0;
		bool active = false;
	};
	map<int, SourceState> states;

	for (int src = 0; src < hash_traffic_table.size(); src++) {
		const vector<NoximCommunication> &communications = hash_traffic_table[src];
		if (communications.empty())
			continue;

		SourceState state;
		state.first_on = communications[0].t_on;
		state.last_off = communications[0].t_off;
		for (const NoximCommunication &communication : communications) {
			state.first_on = min(state.first_on, communication.t_on);
			state.last_off = max(state.last_off, communication.t_off);
			int period_cycle = communication.t_period > 0 ? cycle % communication.t_period : cycle;
			if (period_cycle > communication.t_on && period_cycle < communication.t_off)
				state.active = true;
		}
		states[src] = state;
	}

	fout << "{\n";
	fout << "  \"epoch\": " << epoch << ",\n";
	fout << "  \"cycle\": " << cycle << ",\n";
	fout << "  \"entities\": [\n";
	bool first = true;
	for (const auto &entry : states) {
		const SourceState &state = entry.second;
		const char *status = state.active ? "active" :
			(cycle < state.first_on ? "pending" : "completed");
		if (!first)
			fout << ",\n";
		first = false;
		fout << "    {\"source\": " << entry.first
			 << ", \"status\": \"" << status << "\", \"first_on\": "
			 << state.first_on << ", \"last_off\": " << state.last_off << "}";
	}
	fout << "\n  ]\n";
	fout << "}\n";
	return true;
}

double NoximGlobalTrafficTable::getCumulativePirPor(const int src_id,
						    const int ccycle,
						    const bool pir_not_por,
						    vector < pair < int, double > > &dst_prob)
{
    double cpirnpor = 0.0;

    dst_prob.clear();
	int r_ccycle;
    for (unsigned int i = 0; i < hash_traffic_table[src_id].size(); i++) {
		NoximCommunication comm = hash_traffic_table[src_id][i];
		if (comm.src == src_id) {
			r_ccycle = ccycle % comm.t_period;
			if (r_ccycle > comm.t_on && r_ccycle < comm.t_off) {
				cpirnpor += pir_not_por ? comm.pir : comm.por;
				pair < int, double > dp (comm.dst, cpirnpor);
				dst_prob.push_back(dp);
			}
		}
    }
    return cpirnpor;
}

int NoximGlobalTrafficTable::occurrencesAsSource(const int src_id)
{
	if(NoximGlobalParams::traffic_distribution == TRAFFIC_TABLE_BASED)
		return hash_traffic_table[src_id].size();
	else return 0;
	/*int count = 0;
	
    for (unsigned int i = 0; i < traffic_table.size(); i++)
	if (traffic_table[i].src == src_id)
	    count++;
	
    return count;*/
}
