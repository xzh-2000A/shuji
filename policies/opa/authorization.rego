package huiji.authz

import rego.v1

default decision := {"effect": "deny", "reasons": ["no_matching_rule"], "conditions": [], "policy_version": "huiji.g3.opa.v1"}

allowed_purposes := {"world.artifact.write", "world.batch.write", "mcp.world.write", "device.state.read"}

decision := result if {
	input.relation.allowed == true
	input.subject_id == "self:huiji"
	input.revoked == false
	input.purpose in allowed_purposes
	is_string(input.expires_at)
	time.parse_rfc3339_ns(input.expires_at) > time.now_ns()
	input.risk == "high"
	result := {
		"effect": "require_confirmation",
		"reasons": ["openfga_relation_allowed", "subject_bound_to_self_huiji", "purpose_allowed", "within_deadline", "high_risk_requires_confirmation"],
		"conditions": ["confirmation_required"],
		"policy_version": "huiji.g3.opa.v1",
	}
}

decision := result if {
	input.relation.allowed == true
	input.subject_id == "self:huiji"
	input.revoked == false
	input.purpose in allowed_purposes
	is_string(input.expires_at)
	time.parse_rfc3339_ns(input.expires_at) > time.now_ns()
	input.risk != "high"
	result := {
		"effect": "allow",
		"reasons": ["openfga_relation_allowed", "subject_bound_to_self_huiji", "purpose_allowed", "within_deadline", "risk_low"],
		"conditions": [],
		"policy_version": "huiji.g3.opa.v1",
	}
}
